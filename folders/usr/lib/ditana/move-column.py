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

"""Runs a niri action that moves a column or a window to another workspace or monitor, and leaves no empty named workspace behind.

    move-column.py move-column-to-workspace-down
    move-column.py move-column-to-workspace 3
    move-column.py move-column-to-monitor-left

The arguments are an action of "niri msg action" and what it takes; the key
bindings in workspace-sorting.kdl pass the action that the same key has in
config.kdl.

niri never removes a named workspace, not even an empty one. Where the move
takes the last window out of a named workspace, this takes its name off, and
niri removes it. If the workspace that got the window held none before, it
takes the name over, in place of any name it had.

A workspace declared in config.kdl is left alone, as named-workspaces.py
leaves it alone: it keeps its name when its last window goes, passes it on
to no other workspace, and takes over none. named-workspaces.py tells the
declared workspaces apart from the others and notes them beside niri's
socket (niri_state.read_declared()). Where it has noted none, because it
does not run or has not yet seen niri's workspaces, no workspace counts as
declared.

Moves with the mouse, which no key binding sees, are the business of
named-workspaces.py.
"""

import subprocess
import sys

# No __pycache__ beside the helpers, where nothing would remove it again.
sys.dont_write_bytecode = True
import niri_state  # noqa: E402


def left(before, after):
    """The workspaces that windows left between before and after, two niri_state.State, each with the set of workspaces they went to.

    The windows themselves tell what the action moved, and not the focus,
    which other input may have moved on meanwhile. A window that is being
    dragged is on no workspace; named-workspaces.py looks after those.
    """
    sources = {}
    for i, window in after.windows.items():
        source, target = before.windows.get(i, {}).get('workspace_id'), window['workspace_id']
        if source is not None and target is not None and source != target:
            sources.setdefault(source, set()).add(target)
    return sources


def move(path, action):
    """Runs action in the niri at path and sees to the names of the workspaces it leaves empty; returns the exit status of niri msg."""
    before = niri_state.current(path)
    done = subprocess.run(['niri', 'msg', 'action', *action], stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        return done.returncode
    # niri answers an action once it is done, so what it says now is the
    # result. It answers one that moved nothing the same way, such as a move
    # down from the last workspace.
    after = niri_state.current(path)
    declared = niri_state.read_declared(path)
    for source, targets in left(before, after).items():
        # niri removes an empty workspace without a name on its own.
        name = after.workspaces.get(source, {}).get('name')
        if name is None or source in after.occupied() or source in declared:
            continue
        # niri ignores a name that another workspace still carries, so the
        # source gives it up first. Where it is the one its monitor shows, as
        # after a move to another monitor, niri removes it once that monitor
        # shows another one. A declared workspace keeps its own name, so the
        # name of the source goes away where the window went to one.
        niri_state.ask(path, niri_state.unset_name(source))
        if len(targets) == 1 and not targets & (before.occupied() | declared):
            niri_state.ask(path, niri_state.set_name(*targets, name))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print('usage: move-column.py ACTION [ARGUMENT...]', file=sys.stderr)
        return 2
    return niri_state.for_binding('move-column', lambda path: move(path, argv))


if __name__ == '__main__':
    sys.exit(main())
