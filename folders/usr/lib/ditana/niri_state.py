# Copyright (c) 2026 acrion innovations GmbH
# Authors: Stefan Zipproth, s.zipproth@acrion.ch
#
# This file is part of ditana-config, see https://github.com/acrion/ditana-config
#
# ditana-config is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# ditana-config is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with ditana-config. If not, see <https://www.gnu.org/licenses/>.

"""niri's workspaces and windows, for the helpers that sort and tidy up the workspaces.

named-workspaces.py, which takes the name off a workspace that has become
empty, and row-order.py, which keeps the workspaces sorted, follow niri's
event stream through this module. move-column.py, which niri's key bindings
start, asks niri for the workspaces and windows before and after the action
it runs.

All of them call a workspace a row, since niri stacks the workspaces of an
output on top of each other.

- State keeps the workspaces and windows that niri's event stream
  describes, the way niri-ipc's EventStreamState does
  (niri-ipc/src/state.rs).
- top_row() finds the empty row that stays above the others.
- stream() and follow() read the event stream, request() and ask() send
  niri one request, current() asks for the workspaces and windows as they
  are now, and alive() asks whether niri is still there.
- set_name(), unset_name() and move_to() are the actions that the helpers
  have in common.
- write_declared() and read_declared() pass the workspaces declared in
  config.kdl, which named-workspaces.py tells apart from the others, on to
  move-column.py, through a file beside niri's socket.
- instance_lock() keeps a helper to one instance per niri, and take_lock()
  has the helpers that move something take turns. for_binding() runs one that
  a key binding starts.
"""

import contextlib
import fcntl
import json
import os
import socket
import sys
import time

# Seconds between the end of an event stream and the next connection.
RECONNECT = 1
# Seconds that a helper waits for the lock of take_lock().
LOCK_WAIT = 2.0
# What State.apply() raises when encountering a recognized event it is unable
# to read.
UNREADABLE = (KeyError, TypeError)
NONE = type(None)


def kind_of(event):
    """The name of event, an object with that name as its only key, or None for anything else.

    >>> kind_of({'WindowClosed': {'id': 7}}), kind_of({'a': 1, 'b': 2}), kind_of(['WindowClosed'])
    ('WindowClosed', None, None)
    """
    if isinstance(event, dict) and len(event) == 1:
        kind, = event
        return kind if isinstance(kind, str) else None
    return None


def unreadable(event, error):
    """What to log about an event that State.apply() could not read: its kind and the type of the error, nothing of its content.

    An event can hold a window's title, and the text of an error about it a
    part of that.

    >>> unreadable({'WindowOpenedOrChanged': {'win': {'title': 'secret'}}}, KeyError('window'))
    'cannot read a WindowOpenedOrChanged event: KeyError'
    """
    return f'cannot read a {kind_of(event)} event: {type(error).__name__}'


def required(record, fields):
    """record, once it is an object whose fields have the types niri-ipc gives them: KeyError for one it lacks, TypeError for one of another type.

    fields are (name, types) pairs. A bool is no number here, as it is not
    in niri-ipc.

    >>> required({'id': 1, 'idx': 2}, (('id', (int,)), ('idx', (int,))))['idx']
    2
    >>> required({'id': True}, (('id', (int,)),))
    Traceback (most recent call last):
    TypeError: id
    """
    if not isinstance(record, dict):
        raise TypeError('not an object')
    for field, types in fields:
        if type(record[field]) not in types:
            raise TypeError(field)
    return record


def optional(value, kind):
    """value if it is of type kind, else None: an optional field that is missing or of another type counts as unset.

    >>> optional(12, int), optional({'Id': 12}, int), optional(True, int), optional('foot', str)
    (12, None, None, 'foot')
    """
    return value if type(value) is kind else None


def flag(record, field):
    """Whether record's field is true; missing, or of another type than bool, it is false.

    A newer niri that sent the field as "false" or as an object must not
    have it read as true.

    >>> flag({'is_focused': True}, 'is_focused'), flag({'is_focused': 'false'}, 'is_focused'), flag({}, 'x')
    (True, False, False)
    """
    return record.get(field) is True


def workspace(raw):
    """One of niri's workspaces as State keeps it.

    id and idx are numbers, name and output strings or null; a workspace
    without them cannot be placed, so KeyError or TypeError say it cannot be
    read. The flags read as flag() reads them, and active_window_id as
    optional() does.

    >>> w = workspace({'id': 3, 'idx': 1, 'name': None, 'output': 'DP-1', 'is_active': 'yes'})
    >>> w['is_active'], w['is_focused'], w['active_window_id']
    (False, False, None)
    >>> workspace({'id': 3, 'idx': 1, 'output': 'DP-1'})
    Traceback (most recent call last):
    KeyError: 'name'
    """
    required(raw, (('id', (int,)), ('idx', (int,)), ('name', (str, NONE)), ('output', (str, NONE))))
    w = dict(raw)
    for field in ('is_active', 'is_focused', 'is_urgent'):
        w[field] = flag(raw, field)
    w['active_window_id'] = optional(raw.get('active_window_id'), int)
    return w


def window(raw):
    """One of niri's windows as State keeps it.

    A window without a numeric id cannot be told apart from another one, so
    KeyError or TypeError say it cannot be read. Everything else reads as
    unset when it is missing or of another type: workspace_id as optional()
    reads it (a window on no row, as while it is dragged), title and app_id
    likewise, and the flags as flag() reads them. Where the window stands on
    its row, its layout, is left out: no helper asks, and State does not
    take WindowLayoutsChanged, which would keep it up to date.

    >>> w = window({'id': 7, 'workspace_id': {'Id': 3}, 'title': 'make', 'is_focused': 1,
    ...             'layout': {'pos_in_scrolling_layout': [2, 1]}})
    >>> w['workspace_id'], w['title'], w['app_id'], w['is_focused'], 'layout' in w
    (None, 'make', None, False, False)
    """
    required(raw, (('id', (int,)),))
    w = dict(raw)
    w.pop('layout', None)
    w['workspace_id'] = optional(raw.get('workspace_id'), int)
    w['title'] = optional(raw.get('title'), str)
    w['app_id'] = optional(raw.get('app_id'), str)
    for field in ('is_focused', 'is_floating', 'is_urgent'):
        w[field] = flag(raw, field)
    return w


def listed(body, field, read):
    """The objects in body's list field, each read with read: KeyError or TypeError for a list that cannot be read."""
    items = body[field]
    if not isinstance(items, list):
        raise TypeError(field)
    return [read(item) for item in items]


def integer(body, field):
    """body's field, once it is known to be a number: KeyError or TypeError when it is not one."""
    return required(body, ((field, (int,)),))[field]


def top_row(rows, occupied):
    """1 if the first of an output's rows is an empty one without a name, which nothing moves above, else 0.

    rows are one output's workspaces in niri's order, occupied the ids of
    the rows that hold windows. With empty-workspace-above-first, niri keeps
    such a row at the top of every output, as a place to move a column up
    into. Without it, which is how Ditana configures niri, the first row is
    empty only while the user stays on it after its last window has closed,
    and niri removes it once another row is shown. A named row is never the
    top row, nor is the lone row that an output without windows is left
    with.

    >>> rows = [{'id': i, 'name': n} for i, n in ((1, None), (2, 'mail'), (3, None))]
    >>> top_row(rows, {2}), top_row(rows, {1, 2}), top_row(rows[:1], set())
    (1, 0, 0)
    """
    return int(len(rows) > 1 and rows[0]['name'] is None and rows[0]['id'] not in occupied)


class State:
    """The workspaces and windows as niri's event stream has described them so far, kept the way niri-ipc's EventStreamState keeps them.

    workspaces and windows map ids to niri's objects, as workspace() and
    window() read them.

    apply() takes the events one at a time, each an object with the event's
    name as its only key. Events this does not know change nothing: those
    about anything but workspaces and windows, WindowLayoutsChanged, about
    where windows stand on their rows, which no helper asks (see window()),
    and the ones a newer niri adds. An event this knows but cannot read (its
    body is no object, or a field that has to be there is missing, or of
    another type) raises KeyError or TypeError and changes nothing it would
    have changed, except that a list it cannot read (WorkspacesChanged,
    WindowsChanged) still replaces the one before it, by nothing, whichever
    part of it cannot be read: that part then counts as not received, and
    ready() says False until niri sends a list that can be read; missing()
    names those it waits for. niri sends the rows whole whenever one comes,
    goes, moves or is renamed, but the windows only on a new stream.

    The two are not always consistent with each other between two events,
    just as in niri-ipc: within one refresh niri reports the workspaces
    before the windows, so that a window can point at a row that is gone,
    until the event that closes or moves it. An event about a workspace or
    window this does not hold, which niri-ipc would take for a bug, changes
    nothing.

    >>> s = State()
    >>> s.apply({'WorkspacesChanged': {'workspaces': [
    ...     {'id': 1, 'idx': 1, 'name': None, 'output': 'DP-1', 'is_active': True, 'is_focused': True},
    ...     {'id': 2, 'idx': 2, 'name': None, 'output': 'DP-1', 'is_active': False, 'is_focused': False}]}})
    True
    >>> s.apply({'WorkspaceActivated': {'id': 2, 'focused': True}}), s.apply({'ScreenshotCaptured': {'path': None}})
    (True, False)
    >>> [(w['id'], w['is_active'], w['is_focused']) for w in s.workspaces.values()], s.ready()
    ([(1, False, False), (2, True, True)], False)
    """

    def __init__(self):
        self.clear()

    def clear(self):
        """Forgets everything niri reported, for a new event stream."""
        self.workspaces, self.windows = {}, {}
        # The lists received, according to the kind of the event that carried
        # them.
        self.seen = set()

    def ready(self):
        """Whether niri has sent the workspaces and the windows, as lists that could be read; before that every row would look empty."""
        return not self.missing()

    def missing(self):
        """The lists ready() waits for that the state lacks, each by the kind of the event that carries it, the workspaces first."""
        return [kind for kind in LISTS if kind not in self.seen]

    def apply(self, event):
        """Applies one of niri's events; returns whether it is one this knows (see State)."""
        kind = kind_of(event)
        handle = getattr(self, f'_{kind}', None) if kind in KNOWN else None
        if handle is None:
            return False
        body = event[kind]
        if kind in LISTS:
            # Cleared prior to the body being processed, ensuring that a
            # list which cannot be read, regardless of its form, results in
            # no trace of the prior one.
            self.seen.discard(kind)
            setattr(self, LISTS[kind], {})
        if not isinstance(body, dict):
            raise TypeError(kind)
        handle(body)
        if kind in LISTS:
            self.seen.add(kind)
        return True

    def rows(self, output):
        """The workspaces on output, None for no output, in niri's order."""
        return sorted((w for w in self.workspaces.values() if w['output'] == output), key=lambda w: w['idx'])

    def occupied(self):
        """The ids of the workspaces that hold windows."""
        return {w['workspace_id'] for w in self.windows.values() if w['workspace_id'] is not None}

    # The events, one method each, bearing the name of the event. Each reads
    # all required data before modifying anything, ensuring that an event
    # it fails to read leaves the state unchanged.

    def _WorkspacesChanged(self, body):
        self.workspaces = {w['id']: w for w in listed(body, 'workspaces', workspace)}

    def _WorkspaceUrgencyChanged(self, body):
        found = self.workspaces.get(integer(body, 'id'))
        if found is not None:
            found['is_urgent'] = flag(body, 'urgent')

    def _WorkspaceActivated(self, body):
        activated = self.workspaces.get(integer(body, 'id'))
        if activated is None:
            return
        focused = flag(body, 'focused')
        for w in self.workspaces.values():
            if w['output'] == activated['output']:
                w['is_active'] = w is activated
            if focused:
                w['is_focused'] = w is activated

    def _WorkspaceActiveWindowChanged(self, body):
        found = self.workspaces.get(integer(body, 'workspace_id'))
        if found is not None:
            found['active_window_id'] = optional(body.get('active_window_id'), int)

    def _WindowsChanged(self, body):
        self.windows = {w['id']: w for w in listed(body, 'windows', window)}

    def _WindowOpenedOrChanged(self, body):
        opened = window(body['window'])
        self.windows[opened['id']] = opened
        if opened['is_focused']:
            for w in self.windows.values():
                if w is not opened:
                    w['is_focused'] = False

    def _WindowClosed(self, body):
        self.windows.pop(integer(body, 'id'), None)

    def _WindowFocusChanged(self, body):
        # niri-ipc reads a missing id, an Option, as None; a value of any
        # other type is treated as missing.
        focused = optional(body.get('id'), int)
        for w in self.windows.values():
            w['is_focused'] = w['id'] == focused

    def _WindowFocusTimestampChanged(self, body):
        found = self.windows.get(integer(body, 'id'))
        if found is not None:
            stamp = body.get('focus_timestamp')
            found['focus_timestamp'] = stamp if isinstance(stamp, dict) else None

    def _WindowUrgencyChanged(self, body):
        found = self.windows.get(integer(body, 'id'))
        if found is not None:
            found['is_urgent'] = flag(body, 'urgent')


# The events State is aware of, and for the lists among them the attribute
# each replaces, the workspaces first.
KNOWN = frozenset(name[1:] for name in vars(State) if name.startswith('_') and name[1:2].isupper())
LISTS = {'WorkspacesChanged': 'workspaces', 'WindowsChanged': 'windows'}


def events(lines):
    """The events among lines, niri's event stream: each line parsed as JSON, a line that is not JSON skipped."""
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue


@contextlib.contextmanager
def stream(path):
    """One connection to niri's socket at path that carries its event stream: an iterator over the events, which ends when niri ends the stream.

    Raises ConnectionError when niri refuses the event stream, and OSError or
    ValueError when the connection fails.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(path)
        sock.sendall(b'"EventStream"\n')
        lines = sock.makefile('rb')
        granted(json.loads(lines.readline() or b'null'), 'EventStream')
        yield events(lines)


def request(path, message, timeout=5):
    """Sends one request to niri's socket at path, on a connection of its own, and returns niri's reply (None for none)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(json.dumps(message).encode() + b'\n')
        line = sock.makefile('rb').readline()
    return json.loads(line or b'null')


def granted(reply, message):
    """What niri put under "Ok" in reply, its reply to message; ConnectionError for a refusal."""
    if not isinstance(reply, dict) or 'Ok' not in reply:
        raise ConnectionError(f'niri refused {json.dumps(message)}: {reply}')
    return reply['Ok']


def ask(path, message):
    """What niri at path answers to message under "Ok"; ConnectionError for a refusal, OSError or ValueError when the connection fails."""
    return granted(request(path, message), message)


def current(path):
    """A State that holds the workspaces and windows of the niri at path as they are now.

    Raises what ask() raises, and KeyError or TypeError for an answer that
    cannot be read.
    """
    state = State()
    for kind, what in (('WorkspacesChanged', 'Workspaces'), ('WindowsChanged', 'Windows')):
        state.apply({kind: {LISTS[kind]: ask(path, what)[what]}})
    return state


# Each of these refers to a workspace by its id, which only a request in JSON
# can: the command line of niri takes an index on the focused output or a
# name, and reads a name that looks like a number as an index.

def set_name(workspace_id, name):
    """The action that names a workspace. niri ignores it without a word if any workspace carries the name already."""
    return {'Action': {'SetWorkspaceName': {'name': name, 'workspace': {'Id': workspace_id}}}}


def unset_name(workspace_id):
    """The action that takes the name off a workspace; niri then removes it as soon as it is empty and not shown."""
    return {'Action': {'UnsetWorkspaceName': {'reference': {'Id': workspace_id}}}}


def move_to(workspace_id, index):
    """The action that moves a workspace to index, counted from 1, on its output."""
    return {'Action': {'MoveWorkspaceToIndex': {'index': index, 'reference': {'Id': workspace_id}}}}


def alive(path):
    """Whether niri answers on its socket at path."""
    try:
        ask(path, 'Version')
    except (OSError, ValueError):
        return False
    return True


def follow(path, handle, ended=None):
    """Hands every event of niri's event stream at path to handle, connecting again whenever the stream ends, until niri is gone.

    niri also ends the stream of a reader that has fallen behind. ended(),
    if given, runs after each stream, before the next one, which starts
    with niri's burst that describes everything anew. Returns once niri no
    longer answers.
    """
    while True:
        try:
            with stream(path) as received:
                for event in received:
                    handle(event)
        except (OSError, ValueError):
            pass
        if ended is not None:
            ended()
        if not alive(path):
            return
        time.sleep(RECONNECT)


def declared_path(path):
    """Where named-workspaces.py notes the workspaces declared in config.kdl of the niri at path: beside its socket, as the locks lie (see lock_path()).

    >>> declared_path('/run/user/1000/niri.wayland-1.3428.sock')
    '/run/user/1000/declared-workspaces.niri.wayland-1.3428.sock.json'
    """
    return os.path.join(os.path.dirname(path), f'declared-workspaces.{os.path.basename(path)}.json')


def write_declared(path, ids):
    """Notes ids as those of the workspaces declared in config.kdl of the niri at path; raises OSError where that fails.

    The note goes into a file of its own first, which then takes the place
    of the last one, so that read_declared() finds the one or the other
    whole, never a part of either.
    """
    note = declared_path(path)
    written = f'{note}.{os.getpid()}'
    with open(written, 'w', encoding='utf-8') as f:
        json.dump(sorted(ids), f)
    os.replace(written, note)


def read_declared(path):
    """The ids of the workspaces declared in config.kdl of the niri at path, as named-workspaces.py noted them last.

    Where it has noted none (it does not run, or has not yet seen niri's
    workspaces), or the note is anything but a list of ids, no workspace
    counts as declared.

    >>> read_declared('/nonexistent/niri.sock')
    frozenset()
    """
    try:
        with open(declared_path(path), encoding='utf-8') as f:
            ids = json.load(f)
    except (OSError, ValueError):
        return frozenset()
    if not (isinstance(ids, list) and all(type(i) is int for i in ids)):
        return frozenset()
    return frozenset(ids)


def lock_path(name, path):
    """Where the lock called name lies for the niri at path: beside its socket, in the runtime directory of the user.

    The name of niri's socket holds the pid of its niri, so another niri
    instance gets locks of its own.

    >>> lock_path('row-order', '/run/user/1000/niri.wayland-1.3428.sock')
    '/run/user/1000/row-order.niri.wayland-1.3428.sock.lock'
    """
    return os.path.join(os.path.dirname(path), f'{name}.{os.path.basename(path)}.lock')


def instance_lock(name, path):
    """The lock that keeps a second instance of the helper name from running for the niri at path, or None if another one holds it."""
    lock = open(lock_path(name, path), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def take_lock(path, wait=None):
    """Takes the lock under which one helper at a time moves something in the niri at path: its descriptor, or None after wait seconds (LOCK_WAIT unless given).

    move-column.py holds it from the moment it looks at the windows until it
    is done, and row-order.py for each of its moves: each of them acts on
    what it has seen, and a move of another one in between would make that
    wrong. Closing the descriptor, which the end of
    the process does as well, lets the next one in.
    """
    wait = LOCK_WAIT if wait is None else wait
    fd = os.open(lock_path('moves', path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.01)


def for_binding(name, work):
    """Runs work, a function of the socket of the running niri, for the helper name, which a key binding has started; returns the exit status.

    work runs under the lock of take_lock(), and what it returns is the exit
    status. It is 1, with a line on stderr, where no niri runs, where another
    helper keeps the lock, and where niri cannot be asked or its answer
    cannot be read.
    """
    def failed(text):
        print(f'{name}: {text}', file=sys.stderr)
        return 1

    path = os.environ.get('NIRI_SOCKET')
    if not path:
        return failed('NIRI_SOCKET is not set')
    try:
        lock = take_lock(path)
        if lock is None:
            return failed(f'another helper kept the lock for {LOCK_WAIT} s; nothing is moved')
        try:
            return work(path)
        finally:
            os.close(lock)
    except (OSError, ValueError, *UNREADABLE) as error:
        return failed(f'{type(error).__name__}: {error}')
