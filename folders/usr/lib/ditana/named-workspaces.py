#!/usr/bin/python3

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

"""Takes the name off a named niri workspace that a mouse drag or a closed window leaves empty, so that niri removes it.

niri never removes a named workspace, not even an empty one. Moves by key
binding go through move-column.py, which takes care of that itself. This
watcher covers what no key binding sees:

- A window dragged with the mouse (in the overview, or with Mod held) was the
  last window of a named workspace. That workspace gives up its name, so that
  niri removes it. If the workspace the window was dropped on had no windows
  before, it takes the name over (replacing any name it had), unless it is a
  declared one (see below).
- The last window of a named workspace was closed. The workspace keeps its
  name while its monitor still shows it, so that a window opened there in the
  meantime keeps it. Once the monitor shows another workspace, the name goes,
  and niri removes the workspace. A workspace that was named while empty
  stays as long as no window has been closed in it, and one renamed in the
  meantime stays too. While niri has lost its monitor (unplugged, or not back
  yet after its standby), niri keeps the workspace on another monitor or on
  none, and nothing happens until its monitor shows it again or shows
  another workspace; where it was on none, the monitor it comes back on
  counts as its own.

The name counts as gone once niri no longer reports it, and not once niri
has answered the request to take it off: niri answers every action as
handled, and drops one while the screen is locked. So the request goes out
again whenever niri reports the workspaces or a switch to another one, until
the name is gone, or the workspace, or a window is there again.

A workspace declared in config.kdl is left alone, so that a rule such as
open-on-workspace finds it after its last window as well. niri does not tell
whether a name comes from there or was given in the running session, but a
declared workspace has its name when it first appears, at niri's start or
when niri loads a config.kdl that declares it, whereas niri creates every
other one without a name. A workspace that carries a name when the watcher
first sees it therefore stays as niri keeps it; one named before the watcher
started counts among them. The workspaces seen so far are kept across event
streams, so that a new stream, which reports every workspace with its name,
makes none of them a declared one. The ids of the declared workspaces go to
a note beside niri's socket (niri_state.write_declared()), from which
move-column.py takes them, so that a move by key leaves those workspaces
alone as well. The note is written whenever they change, and goes once niri
is gone: a later niri may get the same socket, with workspaces of its own
under the same ids.

It follows niri's event stream through niri_state, which keeps the
workspaces and windows as the stream describes them, and acts through niri's
socket, where JSON can refer to a workspace by its id. An event niri_state
cannot read changes nothing and is logged on stderr by its kind and the type
of the error. One instance runs per niri instance (spawn-at-startup in
workspace-sorting.kdl); it connects again when niri drops the event stream,
and it ends once that niri is gone. A workspace that waits for its monitor
to show another one when the stream ends goes on waiting on the next stream:
once that stream's workspaces and windows are in, the rule above decides on
what they say, so a switch made in between takes the name, and a window
opened in between keeps it.
"""

import os
import sys

# No __pycache__ beside the helpers, where nothing would remove it again.
sys.dont_write_bytecode = True
import niri_state  # noqa: E402


def report(text):
    print(f'named-workspaces: {text}', file=sys.stderr, flush=True)


def sender(path):
    """A function that sends one request to niri at path and lets a failure pass: the stream's end tells of a niri that is gone."""
    def send(request):
        try:
            niri_state.request(path, request)
        except (OSError, ValueError):
            pass
    return send


def publisher(path, log=report):
    """A function that notes the ids of the declared workspaces beside the socket of niri at path, for move-column.py, and returns whether it could; a failure is logged."""
    def publish(declared):
        try:
            niri_state.write_declared(path, declared)
        except OSError as error:
            log(f'cannot note the declared workspaces for move-column.py: {type(error).__name__}: {error}')
            return False
        return True
    return publish


class Watcher:
    """Applies the two rules to the events of niri's stream, one at a time.

    handle() takes the events, as niri_state.State.apply() does, and raises
    what it raises for an event it cannot read. send stands in for niri's
    socket, so that the rules can be run without niri, and publish, unless
    left out, for the note of the declared workspaces (see publisher()).
    """

    def __init__(self, send, publish=None):
        self.send = send
        self.publish = publish or (lambda declared: True)
        # The id of each named workspace whose last window has been closed,
        # with its name and the monitor it waits on (None while it has
        # none).
        self.closed = {}
        # The ids of the workspaces niri has reported so far, in this event
        # stream or an earlier one, and of those among them that carried a
        # name when niri first reported them: the ones declared in
        # config.kdl.
        self.seen = set()
        self.declared = set()
        # The declared ones as publish() last noted them, None before it
        # has. A note that could not be written is tried again with the
        # next report of the workspaces.
        self.published = None
        self.reset()

    def reset(self):
        """Forgets what niri reported, for a new event stream; the closes still pending stay, for that stream to decide on."""
        self.state = niri_state.State()
        # Window id -> the workspace from which it is being dragged out.
        self.dragged = {}

    def empty(self, workspace):
        return workspace not in self.state.occupied() and workspace not in self.dragged.values()

    def handle(self, event):
        kind = niri_state.kind_of(event)
        # The workspace each window occupied before the event.
        rows = {i: w['workspace_id'] for i, w in self.state.windows.items()}
        if not self.state.apply(event):
            return
        if kind == 'WorkspacesChanged':
            self.note_declared()
        if kind == 'WindowsChanged':
            # The complete list, which niri sends at the start of every
            # stream, following the rows: a drag originating earlier is no
            # longer followed, and any closes still pending are checked
            # against it.
            self.dragged.clear()
        if kind == 'WindowOpenedOrChanged':
            self.window_changed(event[kind]['window']['id'], rows)
        elif kind == 'WindowClosed':
            self.window_closed(event[kind]['id'], rows)
        elif kind in ('WorkspaceActivated', 'WorkspacesChanged', 'WindowsChanged') and self.closed:
            self.check_closed()

    def note_declared(self):
        """Notes the workspaces that niri reports for the first time with a name, and forgets those that are gone; publishes them where that changed them.

        niri never gives a workspace the id of one that is gone, so a
        workspace that is gone does not come back. The first report of the
        workspaces is published even without a declared one, which replaces
        a note that an earlier niri with the same socket may have left.
        """
        for i, w in self.state.workspaces.items():
            if i not in self.seen and w['name'] is not None:
                self.declared.add(i)
        self.seen = set(self.state.workspaces)
        self.declared &= self.seen
        if self.declared != self.published and self.publish(frozenset(self.declared)):
            self.published = set(self.declared)

    def window_changed(self, wid, rows):
        if wid not in rows:
            # A new window.
            return
        before, workspace = rows[wid], self.state.windows[wid]['workspace_id']
        if before is not None and workspace is None:
            # A drag has begun: niri takes the window from its workspace until
            # the drag concludes. A drag that ends in the workspace where it
            # began results in no change, hence no decision is made before the
            # drop.
            self.dragged[wid] = before
        elif before is None and workspace is not None and wid in self.dragged:
            source = self.dragged.pop(wid)
            if source != workspace:
                # The window that was dropped is the sole one the target gained.
                others = {w['workspace_id'] for other, w in self.state.windows.items() if other != wid}
                target_was_empty = workspace not in others and workspace not in self.dragged.values()
                self.dropped(source, workspace, target_was_empty)
        # Any other change of workspace is a move by key binding, which is
        # the business of move-column.py, or by a different program, and
        # there is no decision to make here.

    def dropped(self, source, target, target_was_empty):
        if not self.empty(source) or source in self.declared:
            return
        name = (self.state.workspaces.get(source) or {}).get('name')
        if name is None:
            return
        self.closed.pop(source, None)
        # niri ignores a name currently held by another workspace, requiring the
        # source to relinquish it beforehand. A declared workspace keeps its
        # own name, so the name of the source goes away there.
        self.send(niri_state.unset_name(source))
        if target_was_empty and target in self.state.workspaces and target not in self.declared:
            self.send(niri_state.set_name(target, name))

    def window_closed(self, wid, rows):
        workspace = rows.get(wid)
        if workspace is None:
            workspace = self.dragged.pop(wid, None)
        if workspace is None or not self.empty(workspace):
            return
        current = self.state.workspaces.get(workspace)
        if current is None or current['name'] is None or workspace in self.declared:
            return
        self.closed[workspace] = (current['name'], current['output'])
        self.check_closed()

    def check_closed(self):
        if not self.state.ready():
            # A new stream brings the windows after the rows, and until
            # both have arrived, each row would appear empty.
            return
        for workspace, (name, output) in list(self.closed.items()):
            current = self.state.workspaces.get(workspace)
            if current is None or current['name'] != name or not self.empty(workspace):
                # Gone, renamed, unnamed, or a window is there again: nothing
                # left to be done.
                del self.closed[workspace]
            elif current['is_active']:
                # Still shown. Its monitor is the one to watch from now on, even
                # if the workspace has been moved to another one.
                self.closed[workspace] = (name, current['output'])
            elif current['output'] is not None and output in (None, current['output']):
                # Its monitor shows a different workspace now. The workspace
                # stays noted until niri reports it without its name.
                self.send(niri_state.unset_name(workspace))
            # Otherwise niri has lost its monitor (unplugged, or not back yet
            # after its standby) and keeps the workspace on a different one,
            # or on none, until its own monitor returns and shows it once
            # more.


def run(path, watcher=None, log=report):
    """Feeds niri's event stream at path to watcher (a new Watcher acting on niri unless given) until niri is gone."""
    watcher = watcher or Watcher(sender(path), publisher(path, log))

    def feed(event):
        try:
            watcher.handle(event)
        except niri_state.UNREADABLE as error:
            # A single event that cannot be read must not end the watcher.
            log(niri_state.unreadable(event, error))
    niri_state.follow(path, feed, ended=watcher.reset)


def main():
    path = os.environ.get('NIRI_SOCKET')
    if not path:
        sys.exit('named-workspaces: NIRI_SOCKET is not set')
    lock = niri_state.instance_lock('named-workspaces', path)
    if lock is None:
        return
    run(path)
    # niri is gone. The instance that holds the lock is the one that wrote
    # the note, and the one to take it away.
    try:
        os.unlink(niri_state.declared_path(path))
    except OSError:
        pass


if __name__ == '__main__':
    main()
