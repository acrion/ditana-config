"""A stand-in for niri, for the tests of the helpers in folders/usr/lib/ditana that sort and tidy up its workspaces.

Importing this module points niri's socket, the session bus, the runtime
directory and the home directory nowhere, so that no test, and no helper
under test however it was changed, can reach the session of the user who
runs the tests. A test that needs one of them sets up its own.

Like the helpers, the tests call a workspace a row.
"""

import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True
os.environ['NIRI_SOCKET'] = '/nonexistent/niri.sock'
os.environ['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/nonexistent/bus'
os.environ['XDG_RUNTIME_DIR'] = '/nonexistent'
os.environ['HOME'] = '/nonexistent'
HELPERS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                                        'folders', 'usr', 'lib', 'ditana'))
sys.path.insert(0, HELPERS)

# The duration in seconds of niri's switch to a different row, with the
# default spring and with animations on, as in the niri configuration of the
# skel (src/animation/spring.rs gives 0.29 s).
ANIMATION = 0.3


def load(name):
    """The helper called name, such as row-order.py, as a module."""
    spec = importlib.util.spec_from_file_location(name.removesuffix('.py').replace('-', '_'),
                                                  os.path.join(HELPERS, name))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run(name, *args, timeout=10, **env):
    """Runs the helper called name as a process of its own, with env added to the environment, or taken out where a value is None."""
    environment = {k: v for k, v in dict(os.environ, **env).items() if v is not None}
    return subprocess.run([sys.executable, '-B', os.path.join(HELPERS, name), *args], env=environment,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError('condition not met in time')
        time.sleep(0.01)


def ws(id, idx, output, name=None, active=False, focused=False, window=None):
    """One of niri's workspaces, every field as niri-ipc writes it."""
    return {'id': id, 'idx': idx, 'name': name, 'output': output, 'is_active': active,
            'is_focused': focused, 'is_urgent': False, 'active_window_id': window}


def win(id, workspace, focused=False, place=(1, 1)):
    """One of niri's windows, every field as niri-ipc writes it, at place, its column and tile, or floating where that is None."""
    return {'id': id, 'workspace_id': workspace, 'is_focused': focused, 'title': '', 'app_id': 'foot',
            'pid': None, 'is_floating': place is None, 'is_urgent': False, 'focus_timestamp': None,
            'layout': {'pos_in_scrolling_layout': None if place is None else list(place)}}


class FakeNiri:
    """A stand-in for niri: its socket, and the rows and windows of its layout.

    outputs holds the rows of each output in niri's order, as (id, name,
    window ids); active the row that each output shows, and focus the
    focused window. Every window has a column of its own, except those that
    stand together in one of columns, and the ones in floating. An output
    with an empty row without a name above others is one with
    empty-workspace-above-first, which niri takes per output; any other one
    is as Ditana configures niri, without it.

    Every client that asks for the event stream gets the burst niri sends
    first, then an event for each change. Other requests are recorded in
    requests; actions are applied the way niri's layout does at a8562a1
    (move_workspace_to_idx in src/layout/monitor.rs, set_workspace_name in
    src/layout/mod.rs): a move takes the row out and puts it in at index - 1,
    clamped to the last place, adds a fresh empty row at the top or bottom
    where niri does, and removes the empty unnamed rows that are not active.
    While the screen is locked, niri drops every action and answers it as
    handled all the same (do_action in src/input/mod.rs).

    niri writes the reply to an action before the events that the action
    caused: the action runs in an idle callback that wakes the reply's task
    (src/ipc/server.rs, Request::Action), the events are queued by the
    refresh that follows (ipc_refresh_layout, called from refresh in
    src/niri.rs), and in the next pass of the event loop the reply's task
    runs first. The stand-in keeps that order, and lag puts that many
    seconds between the reply and the events.
    """

    def __init__(self, path, outputs, active, focus, columns=(), floating=()):
        self.path = path
        self.lock = threading.RLock()
        self.rows = {o: [{'id': i, 'name': n} for i, n, _ in rows] for o, rows in outputs.items()}
        self.windows = {w: i for rows in outputs.values() for i, _, ids in rows for w in ids}
        self.columns = {w: column[0] for column in columns for w in column}
        self.floating = set(floating)
        self.above_first = {o: len(rows) > 1 and rows[0][1] is None and not rows[0][2]
                            for o, rows in outputs.items()}
        self.active = dict(active)
        self.focus = focus
        self.focused_output = next(iter(self.rows))
        if focus:
            self.focused_output = self.output_of(self.windows[focus])
            self.active[self.focused_output] = self.windows[focus]
        self.off = False
        self.locked = False
        self.requests = []
        self.streams = []
        self.stream_count = 0
        self.next_id = 1000
        self.lag = 0
        # The events triggered by the request, which are emitted after the
        # reply; None when no request is currently being answered.
        self.deferred = None
        self.animation = None
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    # What the tests examine.

    def actions(self):
        with self.lock:
            return [r for r in self.requests if isinstance(r, dict) and 'Action' in r]

    def order(self, output='DP-1'):
        with self.lock:
            return [r['id'] for r in self.rows[output]]

    def names(self):
        with self.lock:
            return {r['id']: r['name'] for rows in self.rows.values() for r in rows}

    def holding(self, row_id):
        """The windows on the row with this id."""
        with self.lock:
            return sorted(w for w, r in self.windows.items() if r == row_id)

    # What niri reports.

    def output_of(self, row_id):
        """The output of the row with this id, or None when the stand-in has no such row."""
        return next((o for o, rows in self.rows.items() if any(r['id'] == row_id for r in rows)), None)

    def holds_windows(self, row_id):
        return row_id in self.windows.values()

    def column(self, window):
        """The windows in the column of window, or window alone where it floats."""
        if window in self.floating:
            return [window]
        return [w for w, r in self.windows.items() if r == self.windows[window] and w not in self.floating
                and self.columns.get(w, w) == self.columns.get(window, window)]

    def place(self, window):
        """The column and tile of window, counted from 1, or None where it floats."""
        if window in self.floating:
            return None
        columns = []
        for w, r in self.windows.items():
            if r == self.windows[window] and w not in self.floating and self.columns.get(w, w) not in columns:
                columns.append(self.columns.get(w, w))
        return columns.index(self.columns.get(window, window)) + 1, self.column(window).index(window) + 1

    def active_window(self, row_id):
        """The focused window if it is on the row with this id, or else its first one."""
        if self.focus is not None and self.windows.get(self.focus) == row_id:
            return self.focus
        return next((w for w, r in self.windows.items() if r == row_id), None)

    def workspaces(self):
        if self.off:
            kept = [r for rows in self.rows.values() for r in rows if self.holds_windows(r['id']) or r['name']]
            return [ws(r['id'], idx, None, r['name'], window=self.active_window(r['id']))
                    for idx, r in enumerate(kept, 1)]
        out = []
        for output, rows in self.rows.items():
            for idx, r in enumerate(rows, 1):
                active = self.active.get(output) == r['id']
                out.append(ws(r['id'], idx, output, r['name'], active, active and output == self.focused_output,
                              self.active_window(r['id'])))
        return out

    def window(self, window_id):
        return win(window_id, self.windows[window_id], window_id == self.focus, self.place(window_id))

    def window_list(self):
        return [self.window(w) for w in self.windows]

    def burst(self):
        return [{'WorkspacesChanged': {'workspaces': self.workspaces()}},
                {'WindowsChanged': {'windows': self.window_list()}},
                {'KeyboardLayoutsChanged': {'keyboard_layouts': {'names': ['custom'], 'current_idx': 0}}},
                {'OverviewOpenedOrClosed': {'is_open': False}},
                {'ConfigLoaded': {'failed': False}},
                {'CastsChanged': {'casts': []}},
                {'TouchpadToggled': {'on': True}}]

    def push(self, *events):
        """Sends events to every event stream, or after the reply while a request is being answered."""
        if self.deferred is not None:
            self.deferred += events
            return
        data = b''.join(json.dumps(e).encode() + b'\n' for e in events)
        for conn in list(self.streams):
            try:
                conn.sendall(data)
            except OSError:
                self.streams.remove(conn)

    def changed(self):
        self.push({'WorkspacesChanged': {'workspaces': self.workspaces()}})

    def snapshot(self):
        return json.dumps(self.rows)

    def report(self, before, *events):
        """Pushes events after the rows, if they changed since before, as niri's refresh does."""
        if self.snapshot() != before:
            events = ({'WorkspacesChanged': {'workspaces': self.workspaces()}},) + events
        self.push(*events)

    # The socket.

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            line = conn.makefile('rb').readline()
            request = json.loads(line)
        except (OSError, ValueError):
            conn.close()
            return
        with self.lock:
            if request == 'EventStream':
                self.stream_count += 1
                lines = [{'Ok': 'Handled'}] + self.burst()
                conn.sendall(b''.join(json.dumps(item).encode() + b'\n' for item in lines))
                self.streams.append(conn)
                return
            self.requests.append(request)
            self.deferred = []
            try:
                reply = self.answer(request)
            finally:
                events, self.deferred = self.deferred, None
            try:
                conn.sendall(json.dumps(reply).encode() + b'\n')
            except OSError:
                pass
            if events:
                time.sleep(self.lag)
                self.push(*events)
        conn.close()

    def answer(self, request):
        if request == 'Version':
            return {'Ok': {'Version': 'stand-in'}}
        if request == 'Workspaces':
            return {'Ok': {'Workspaces': self.workspaces()}}
        if request == 'Windows':
            return {'Ok': {'Windows': self.window_list()}}
        if isinstance(request, dict) and 'Action' in request:
            if self.locked:
                return {'Ok': 'Handled'}
            (name, args), = request['Action'].items()
            before, shown = self.snapshot(), (dict(self.active), self.focused_output)
            events = list(getattr(self, name)(**args) or ())
            if self.snapshot() == before and (self.active, self.focused_output) != shown:
                events.insert(0, {'WorkspaceActivated': {'id': self.active[self.focused_output], 'focused': True}})
            self.report(before, *events)
            return {'Ok': 'Handled'}
        return {'Err': 'unknown request'}

    # niri's actions. Those that move windows return the events about them.

    def fresh(self):
        self.next_id += 1
        return {'id': self.next_id, 'name': None}

    def clean_up(self, output):
        rows = self.rows[output]
        for i in range(len(rows) - 2, int(self.above_first[output]) - 1, -1):
            if self.active.get(output) != rows[i]['id'] and rows[i]['name'] is None \
                    and not self.holds_windows(rows[i]['id']):
                del rows[i]
        if (self.above_first[output] and len(rows) == 2
                and not any(r['name'] is not None or self.holds_windows(r['id']) for r in rows)):
            del rows[1]
            self.active[output] = rows[0]['id']

    def animate(self, output):
        """niri's switch to another row of output, at whose end it removes a row that was left empty (advance_animations in src/layout/monitor.rs), unless a row moves before that."""
        def over():
            with self.lock:
                if self.animation is timer:
                    self.animation = None
                    before = self.snapshot()
                    self.clean_up(output)
                    self.report(before)

        timer = threading.Timer(ANIMATION, over)
        timer.daemon = True
        self.animation = timer
        timer.start()

    def MoveWorkspaceToIndex(self, index, reference):
        output = self.output_of(reference['Id'])
        # niri disregards any attempt to move a row it no longer possesses
        # (src/input/mod.rs) and any move while it has no monitor
        # (src/layout/mod.rs), and answers either as handled.
        if self.off or output is None:
            return
        rows = self.rows[output]
        old = next(i for i, r in enumerate(rows) if r['id'] == reference['Id'])
        new = min(max(index - 1, 0), len(rows) - 1)
        if old == new:
            return
        # niri ends a running switch to another row here, so the empty rows
        # it kept for the animation vanish immediately.
        self.animation = None
        rows.insert(new, rows.pop(old))
        if max(old, new) == len(rows) - 1:
            rows.append(self.fresh())
        if self.above_first[output] and min(old, new) == 0:
            rows.insert(0, self.fresh())
        self.clean_up(output)

    def SetWorkspaceName(self, name, workspace):
        # niri's eq_ignore_ascii_case, spelled out independently of fold() in
        # row-order.py.
        def same(a, b):
            return len(a) == len(b) and all(x == y or ('A' <= x <= 'Z' and chr(ord(x) + 32) == y)
                                            or ('A' <= y <= 'Z' and chr(ord(y) + 32) == x) for x, y in zip(a, b))
        if any(r['name'] is not None and same(r['name'], name) for rows in self.rows.values() for r in rows):
            return
        output = self.output_of(workspace['Id'])
        if output is None:
            return
        rows = self.rows[output]
        row = next(r for r in rows if r['id'] == workspace['Id'])
        row['name'] = name
        if self.above_first[output] and rows[0] is row:
            rows.insert(0, self.fresh())
        if rows[-1] is row:
            rows.append(self.fresh())

    def UnsetWorkspaceName(self, reference):
        output = self.output_of(reference['Id'])
        if output is None:
            return
        next(r for r in self.rows[output] if r['id'] == reference['Id'])['name'] = None
        if self.animation is None:
            self.clean_up(output)

    def MoveColumnToWorkspace(self, reference, focus):
        if 'Id' in reference:
            return self.move_column(reference['Id'], focus)
        rows = self.rows[self.focused_output]
        return self.move_column(rows[min(max(reference['Index'] - 1, 0), len(rows) - 1)]['id'], focus)

    def MoveColumnToWorkspaceDown(self, focus):
        return self.move_column(self.beside(1), focus)

    def MoveColumnToWorkspaceUp(self, focus):
        return self.move_column(self.beside(-1), focus)

    def MoveColumnToNewWorkspaceAbove(self, reference, focus):
        return self.move_column_to_new_row(reference, 0, focus)

    def MoveColumnToNewWorkspaceBelow(self, reference, focus):
        return self.move_column_to_new_row(reference, 1, focus)

    def move_column_to_new_row(self, reference, below, focus):
        """move_column_to_new_workspace in src/layout/mod.rs at 2fbc6f3 (niri-git r322), for the active row of the focused output.

        A new row right above or below the active one takes the column: the
        empty row at the top, where it is to go first on an output with
        empty-workspace-above-first, and the empty row at the bottom, where
        it is to go last (add_or_reuse_empty_workspace_at in
        src/layout/monitor.rs). Without a focused window, niri adds no row.
        """
        assert reference is None, 'the stand-in takes no reference'
        if self.off or self.focus is None:
            return None
        rows = self.rows[self.focused_output]
        idx = next(i for i, r in enumerate(rows) if r['id'] == self.active[self.focused_output]) + below
        if not (self.above_first[self.focused_output] and idx == 0):
            if idx >= len(rows) - 1:
                idx = len(rows) - 1
            else:
                rows.insert(idx, self.fresh())
        return self.move_column(rows[idx]['id'], focus)

    def MoveColumnToMonitorLeft(self):
        # The outputs stand from right to left in the order given; niri puts
        # the column on the row that the other monitor shows.
        outputs = list(self.rows)
        left = outputs[outputs.index(self.focused_output) + 1:]
        return self.move_column(self.active[left[0]]) if left else None

    def beside(self, step):
        rows = [r['id'] for r in self.rows[self.focused_output]]
        at = rows.index(self.active[self.focused_output]) + step
        return rows[min(max(at, 0), len(rows) - 1)]

    def move_column(self, target, focus=True):
        """The column of the focused window, or that window alone where it floats, goes to the row target.

        With focus, the focus follows the column: target becomes the active
        row of its output and the focused one. Without, the row the column
        left stays active and keeps the focus, on another of its windows or
        on none.
        """
        if self.off or self.focus is None or self.windows[self.focus] == target:
            return None
        source = self.windows[self.focus]
        moving = self.column(self.focus)
        for window in moving:
            # Taken out and put in again, it stands behind the windows that
            # are there already.
            del self.windows[window]
            self.windows[window] = target
        output = self.output_of(target)
        rows = self.rows[output]
        if rows[-1]['id'] == target:
            rows.append(self.fresh())
        if self.above_first[output] and rows[0]['id'] == target:
            rows.insert(0, self.fresh())
        if not focus:
            self.focus = next((w for w, r in self.windows.items() if r == source), None)
            return ([{'WindowOpenedOrChanged': {'window': self.window(w)}} for w in moving]
                    + [{'WindowFocusChanged': {'id': self.focus}}])
        if self.active[output] != target:
            self.animate(output)
        self.active[output], self.focused_output = target, output
        return [{'WindowOpenedOrChanged': {'window': self.window(w)}} for w in moving]

    # What happens in niri while a helper is running.

    def lock_screen(self):
        """The lock screen comes up; actions are dropped from here on."""
        with self.lock:
            self.locked = True

    def unlock_screen(self):
        with self.lock:
            self.locked = False

    def declare(self, name):
        """niri loads a config.kdl that declares a workspace called name, which no row carries: a new row with that name comes first on the focused output, below the empty row at the top where there is one (ensure_named_workspace in src/layout/mod.rs, insert_workspace in src/layout/monitor.rs)."""
        with self.lock:
            row = dict(self.fresh(), name=name)
            self.rows[self.focused_output].insert(int(self.above_first[self.focused_output]), row)
            self.changed()
            return row['id']

    def switch(self, row_id, window):
        """Mod+Page_Down and the like: another row becomes active, and its window gets the focus."""
        with self.lock:
            output = self.output_of(row_id)
            self.active[output], self.focused_output, self.focus = row_id, output, window
            self.push({'WorkspaceActivated': {'id': row_id, 'focused': True}},
                      {'WindowFocusChanged': {'id': window}})

    def move_column_to_top(self, window):
        """Moves the window's column into the empty row at the top, which then is no longer empty."""
        with self.lock:
            output = self.output_of(self.windows[window])
            top = self.rows[output][0]
            self.windows[window] = top['id']
            self.rows[output].insert(0, self.fresh())
            self.active[output], self.focused_output, self.focus = top['id'], output, window
            self.clean_up(output)
            self.changed()
            self.push({'WindowOpenedOrChanged': {'window': self.window(window)}})

    def move_column_into(self, window, row_id):
        """Moves the window's column into row_id, a row that holds windows: move-column-to-workspace-up or -down.

        The focus follows the column, and niri switches to row_id with an
        animation (see animate()).
        """
        with self.lock:
            output = self.output_of(row_id)
            self.windows[window] = row_id
            self.active[output], self.focused_output, self.focus = row_id, output, window
            self.push({'WorkspaceActivated': {'id': row_id, 'focused': True}},
                      {'WindowOpenedOrChanged': {'window': self.window(window)}})
            self.animate(output)

    def leave(self, row_id):
        """What niri's remove_window does to the row a window left (src/layout/mod.rs).

        The row goes at once if it is empty now and has no name, is neither
        active nor last, and no switch of rows runs; an output with
        empty-workspace-above-first left with two empty rows keeps one.
        """
        if self.animation is None:
            self.clean_up(self.output_of(row_id))

    def close_window(self, window):
        """The window closes; the focus goes to another window of its row, or to none."""
        with self.lock:
            before = self.snapshot()
            row_id = self.windows.pop(window)
            self.leave(row_id)
            events = []
            if self.focus == window:
                self.focus = next((w for w, r in self.windows.items() if r == row_id), None)
                if self.focus is not None:
                    events.append({'WindowFocusChanged': {'id': self.focus}})
            events.append({'WindowClosed': {'id': window}})
            if self.focus is None:
                events.append({'WindowFocusChanged': {'id': None}})
            self.report(before, *events)

    def open_window(self, window, row_id):
        """A window opens on row_id with the focus; niri adds an empty row below the bottom one it lands on."""
        with self.lock:
            before = self.snapshot()
            rows = self.rows[self.output_of(row_id)]
            self.windows[window] = row_id
            if rows[-1]['id'] == row_id:
                rows.append(self.fresh())
            self.focus = window
            self.report(before, {'WindowOpenedOrChanged': {'window': self.window(window)}})

    def drag(self, window):
        """The mouse takes the window out of its row: niri reports it on no workspace while it is moved."""
        with self.lock:
            before = self.snapshot()
            source = self.windows[window]
            self.windows[window] = None
            self.leave(source)
            self.report(before, {'WindowOpenedOrChanged': {'window': self.window(window)}})

    def drop(self, window, row_id):
        """The mouse puts the window on row_id, which becomes the active and focused row (interactive_move_end)."""
        with self.lock:
            before = self.snapshot()
            output = self.output_of(row_id)
            rows = self.rows[output]
            self.windows[window] = row_id
            if rows[-1]['id'] == row_id:
                rows.append(self.fresh())
            activated = (self.active.get(output), self.focused_output) != (row_id, output)
            self.active[output], self.focused_output, self.focus = row_id, output, window
            events = [{'WindowOpenedOrChanged': {'window': self.window(window)}}]
            if activated and self.snapshot() == before:
                events.insert(0, {'WorkspaceActivated': {'id': row_id, 'focused': True}})
            self.report(before, *events)

    def remove_output(self, output):
        """Takes output away, one without the focus, as remove_output in src/layout/mod.rs does.

        Its rows that hold windows or have a name come right before the last
        row of the other output, in their order (append_workspaces in
        src/layout/monitor.rs), and that output keeps its active row.
        """
        with self.lock:
            came = [r for r in self.rows.pop(output) if self.holds_windows(r['id']) or r['name']]
            del self.active[output]
            other, = self.rows
            self.rows[other][-1:-1] = came
            self.clean_up(other)
            self.changed()

    def move_workspace_to_monitor(self, output):
        """niri msg action move-workspace-to-monitor output: the focused row goes to output and keeps the focus.

        That is move_workspace_to_output_by_id in src/layout/mod.rs at
        a8562a1 with activate: the row leaves its output, where the row above
        it becomes the active one (remove_workspace_by_idx in
        src/layout/monitor.rs), comes in right below the active row of output
        (insert_workspace) and becomes the active row there, on the focused
        monitor. Its window keeps the focus, so niri reports the rows alone.
        """
        with self.lock:
            source = self.focused_output
            rows = self.rows[source]
            n = next(i for i, r in enumerate(rows) if r['id'] == self.active[source])
            assert 0 < n < len(rows) - 1, n
            row = rows.pop(n)
            self.active[source] = rows[n - 1]['id']
            there = self.rows[output]
            k = next(i for i, r in enumerate(there) if r['id'] == self.active[output]) + 1
            there.insert(min(k, len(there) - 1), row)
            self.active[output], self.focused_output = row['id'], output
            self.clean_up(source)
            self.clean_up(output)
            self.changed()

    def unplug(self):
        """niri loses every monitor, as when the last one is unplugged or drops off in its standby: it keeps the rows that hold windows or have a name on no output, in one list (MonitorSet::NoOutputs in src/layout/mod.rs).

        Monitors that niri merely powers off (power-off-monitors) keep their
        outputs, which is no change to the stand-in.
        """
        with self.lock:
            self.off = True
            self.changed()

    def plug_in(self):
        """The monitors come back, each with the row it showed last (last_active_workspace_id)."""
        with self.lock:
            self.off = False
            self.changed()

    def drop_streams(self):
        """What niri does to a reader that has fallen behind."""
        with self.lock:
            for conn in self.streams:
                conn.close()
            self.streams = []

    def close(self):
        """Ends the stand-in: it accepts no connection from here on, and its streams end.

        The thread that accepts connections ends before the socket closes.
        A thread still waiting in accept() on a socket that has been closed
        could otherwise take a connection on the socket of the next test,
        which gets the same descriptor, and answer it.
        """
        with self.lock:
            if self.animation is not None:
                self.animation.cancel()
                self.animation = None
        try:
            self.server.shutdown(socket.SHUT_RDWR)
        except OSError:
            # Closed before: a test that ends niri itself closes it once more
            # in its cleanup.
            pass
        self.thread.join(5)
        self.server.close()
        if os.path.exists(self.path):
            os.unlink(self.path)
        self.drop_streams()
