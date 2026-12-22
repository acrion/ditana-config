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

"""Keeps niri's workspaces sorted by when they were last typed into, prioritized ones first.

niri stacks the workspaces of a monitor on top of each other, so they are
called rows here. A row counts as used when a key is typed into one of its
windows: a printable character, Return, Backspace, Delete or Tab, pressed
without Super (Super combinations are niri's key bindings), or a lone tap of
Shift, for a row that is only read or used with the mouse. The used row then
moves to where the two groups meet on its monitor: a prioritized row, one
whose name begins with "★ ", to the end of the prioritized rows, any other
row right after them. The prioritized row and the other row typed into last
thus stand next to each other, one Mod+Page_Up or Mod+Page_Down apart, and
the rows nobody types into drift away from them, the prioritized ones up and
the others down.

The prioritized rows stay in front, and each group keeps its order. When a
row without the marker gets in front of one with it (Mod+Ctrl+Shift+Page_Up
puts a new row right above the one it starts from), or Mod+Shift+Page_Up or
Mod+Shift+Page_Down swaps two rows across where the groups meet, the rows
are put back with as few moves as possible, so the prioritized row typed
into last stays at the end of its group. Only a prioritized row that niri
has brought over from another monitor joins its group at the top instead,
among the rows used longest ago, unless it is typed into: niri appends the
rows of a monitor that goes away right before the last row of another one,
and puts a row moved to another monitor right below the active row there.
One that move-workspace-to-monitor brings over with the focus is the row
being worked in, though, and counts as used at once. A row that gets the
marker moves to the end of the prioritized rows, which is usually where it
stands already, one that loses it to the front of the others. Keys, the
marker and this check all work towards one order of the rows, so that no
move undoes another.

"row-order.py toggle-priority" adds the marker to the name of the focused
row or takes it away (Mod+Shift+N in workspace-sorting.kdl). An unnamed row
cannot be prioritized, and neither can a name that another row already
carries; both are refused with a notification.

The keys come from niri's accessibility interface on the session bus
(org.freedesktop.a11y.KeyboardMonitor, WatchKeyboard), which is there for
screen readers and reports every key before niri looks at its key bindings,
passwords included. Each one is reduced on arrival to whether it counts, and
its event is let go as soon as that is decided; no key, character or keycode
is kept or written anywhere, and the process writes no core dump, which
would hold the last of them (see no_core_dump()). A key counts for the row
of the window niri reports as focused, which it does not while rofi, the
lock screen or the overview has the keyboard, and only if the focus has been
the same for 0.1 s before and after it, so that a key that arrives around a
switch of rows is not credited to the wrong one.

The moves go through niri's socket (MoveWorkspaceToIndex by id), one at a
time under the lock that move-column.py takes as well. niri answers a move
before it reports the rows the move changed, so the next move is planned
only once that report is in. Nothing moves while niri has no monitor at all,
as when the last one is unplugged or drops off in its standby: niri then
keeps all rows on no output, in one list, focuses none and ignores moves.
Monitors that niri merely powers off (power-off-monitors) keep their rows; a
key counts there as always, the one that wakes them included, and the rows
move. One instance runs per niri instance (spawn-at-startup in
workspace-sorting.kdl); it connects again when niri drops the event stream
and ends once niri is gone.
"""

import collections
import ctypes
import html
import os
import queue
import resource
import shutil
import string
import subprocess
import sys
import threading
import time

# No __pycache__ beside the helpers, where nothing would remove it again.
sys.dont_write_bytecode = True
import niri_state  # noqa: E402

MARKER = '★ '
# The modifier xkb gives to Super. The other modifiers that a key can come
# with do not rule it out: Mod5 (AltGr) and Mod3 (the fifth level of layouts
# such as Neo) type characters, Mod2 is Num Lock, and xkb turns a letter
# pressed with Ctrl into a control character anyway.
MOD4 = 0x40
# Return, KP_Enter, BackSpace, Delete, Tab, ISO_Left_Tab: these keys
# modify text without producing a printable character.
EDITING = frozenset({0xff0d, 0xff8d, 0xff08, 0xffff, 0xff09, 0xfe20})
SHIFT = frozenset({0xffe1, 0xffe2})
# Seconds: the maximum duration of a Shift tap; the pause after which no
# key is considered held anymore; the length of time the focus must remain
# unchanged before and after a key press; the duration for which the rows
# must remain unchanged before group checks are performed.
TAP = 1.0
IDLE = 10.0
STEADY = 0.1
SETTLE = 0.2
# Seconds to wait for niri to issue a report on the daemon's own move;
# once that passes, the next move is planned based on the current state
# of the rows.
CONFIRM = 1.0
# Seconds to wait before watching the keyboard again, growing with
# every consecutive failure.
RETRY = (1, 2, 4, 8, 16, 30)
# Seconds to wait for niri's answer to WatchKeyboard.
WATCH_WAIT = 5
# The option of prctl() that makes a process dumpable or not
# (linux/prctl.h).
PR_SET_DUMPABLE = 4
A11Y_NAME = 'org.freedesktop.a11y.Manager'
A11Y_PATH = '/org/freedesktop/a11y/Manager'
A11Y_KEYBOARD = 'org.freedesktop.a11y.KeyboardMonitor'
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def report(text):
    print(f'row-order: {text}', file=sys.stderr, flush=True)


def no_core_dump():
    """Keeps this process from ever writing a core dump: a crash would leave the key typed last in it, and whatever else of the keys is still in memory.

    Ditana's Developer profile leaves core dumps on. A process that is not
    dumpable gets none at all, whatever the kernel's core_pattern names, and
    no other process of the user can read its memory either. RLIMIT_CORE at
    0 keeps the kernel from writing a core file and systemd-coredump, which
    Arch's core_pattern names, from storing one, for the case that prctl()
    is not to be had.
    """
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def prioritized(name):
    """Whether a row with this name belongs to the prioritized group.

    >>> prioritized('★ Mail'), prioritized('Mail'), prioritized('★Mail'), prioritized(None)
    (True, False, False, False)
    """
    return name is not None and name.startswith(MARKER)


def fold(name):
    """name as niri compares names: ASCII letters without case, all other letters as they are.

    >>> fold('★ Ärger AB') == fold('★ Ärger ab'), fold('Ärger') == fold('ärger')
    (True, False)
    """
    return name.translate(ASCII_LOWER)


def typing(state, keysym, unichar):
    """Whether a key press types into the focused window: a printable character or an editing key, without Super.

    state is the modifier mask from before the key. Ctrl with a letter is not
    typing, since xkb turns it into a control character (Ctrl+C gives 0x03).

    >>> typing(0, 0x61, 0x61), typing(MOD4, 0x61, 0x61), typing(0, 0xff0d, 0x0d), typing(0, 0xff1b, 0x1b)
    (True, False, True, False)
    """
    if state & MOD4:
        return False
    return (unichar >= 0x20 and unichar != 0x7f) or keysym in EDITING


class Keys:
    """Reduces niri's key events to the moments at which they count as use of the focused row.

    feed() takes one KeyEvent and says whether it counts: a typing press, or
    the release that ends a Shift tap (Shift pressed while no other key is
    down and released within TAP seconds with no other key in between). Of
    the keys it keeps only how many are down, when a lone Shift went down,
    and when the last key event came.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.down = 0
        self.shift_at = None
        self.last = None

    def feed(self, released, state, keysym, unichar, now):
        if self.last is not None and now - self.last > IDLE:
            # A release that never occurred (around a VT switch, for instance)
            # would keep the count up and prevent every Shift tap permanently.
            # A key that is genuinely held throughout the pause is instead
            # disregarded, which at worst allows a Shift tap to register while
            # it remains pressed.
            self.down = 0
        self.last = now
        shift = keysym in SHIFT
        if not released:
            lone = shift and self.down == 0 and not state & MOD4
            self.shift_at = now if lone else None
            self.down += 1
            return typing(state, keysym, unichar)
        self.down = max(self.down - 1, 0)
        pressed, self.shift_at = self.shift_at, None
        return shift and pressed is not None and now - pressed <= TAP


def arranged(rows, occupied, first=(), joining=()):
    """The order of an output's rows that the moves work towards: their ids from top to bottom.

    rows are one output's rows in niri's order, occupied the ids of the rows
    that hold windows, first the ids of the rows that lead their group, the
    latest last, and joining the ids of rows that join their group at its
    top. niri's empty top row (niri_state.top_row()) stays first, the
    prioritized rows follow and then the others. The rows in first lead
    their group from where the two groups meet: among the prioritized rows
    they come last, the latest at the very end, and among the others first,
    the latest in front, so that the prioritized row and the other row used
    last stand next to each other. The prioritized rows in joining that are
    not in first come before the other prioritized rows, among the rows used
    longest ago. The other rows of each group keep the order they have.

    >>> names = (None, '★ Mail', None, '★ Chat', None, None)
    >>> rows, occupied = [{'id': i, 'name': name} for i, name in enumerate(names, 1)], {2, 3, 4, 5}
    >>> arranged(rows, occupied), arranged(rows, occupied, [2, 5]), arranged(rows, occupied, joining=[4])
    ([1, 2, 4, 3, 5, 6], [1, 4, 2, 5, 3, 6], [1, 4, 2, 3, 5, 6])
    """
    top = niri_state.top_row(rows, occupied)
    middle = rows[top:]
    present = {w['id'] for w in middle}
    lead = [i for i in first if i in present]
    marked = {w['id']: prioritized(w['name']) for w in middle}
    joins = set(joining)
    rest = [w['id'] for w in middle if w['id'] not in lead]
    order = [w['id'] for w in rows[:top]]
    order += [i for i in rest if marked[i] and i in joins] + [i for i in rest if marked[i] and i not in joins]
    order += [i for i in lead if marked[i]]
    order += [i for i in reversed(lead) if not marked[i]] + [i for i in rest if not marked[i]]
    return order


def regroup(rows, occupied, first=(), joining=()):
    """The next move towards arranged(rows, occupied, first, joining): (id, index), or None.

    rows, occupied, first and joining are as for arranged(). The rows that
    stay are the most that already stand in that order; on a tie a row in
    first moves rather than stays, and a row without the marker rather than
    one with it. The others move one at a time, straight to their place
    among the rows that stay: from the back the last one that has to go
    down, then from the front the first one that has to go up. The rows
    that are not in first thus never pass one another within their part of
    that order (the prioritized rows in joining, the other prioritized
    rows, the rows without the marker), so the order sought stays the same
    after every move, and repeated after each move this takes the fewest
    moves there are. niri's empty row at the top, where there is one, and
    the empty row at the bottom always stay, so no move goes above the one
    or to the last place behind the other.

    >>> rows = [{'id': i, 'name': name} for i, name in ((1, None), (2, None), (3, '★ Mail'), (4, None), (5, None))]
    >>> regroup(rows, {2, 3, 4}), regroup(rows, {2, 3, 4}, [4])
    ((2, 3), (2, 4))
    """
    goal = arranged(rows, occupied, first, joining)
    ids = [w['id'] for w in rows]
    if ids == goal:
        return None
    rank = {i: n for n, i in enumerate(goal)}
    lead = set(first)
    marked = {w['id']: prioritized(w['name']) for w in rows}
    # For every row, the best of the runs of rows that already stand in the
    # order sought and end with it: its weight (rows, less the rows in first,
    # prioritized rows) and the row immediately preceding it within the run.
    runs = []
    for j, i in enumerate(ids):
        own = (1, -(i in lead), int(marked[i]))
        run = (own, None)
        for k in range(j):
            if rank[ids[k]] < rank[i]:
                weight = tuple(a + b for a, b in zip(runs[k][0], own))
                if weight > run[0]:
                    run = (weight, k)
        runs.append(run)
    end = max(range(len(ids)), key=lambda j: runs[j][0])
    stay = []
    while end is not None:
        stay.append(ids[end])
        end = runs[end][1]
    stay.reverse()
    position = {i: n for n, i in enumerate(ids)}

    def below(i):
        return next((k for k in reversed(stay) if rank[k] < rank[i]), None)

    def above(i):
        return next((k for k in stay if rank[k] > rank[i]), None)

    moving = [i for i in ids if i not in stay]
    down = [i for i in moving if below(i) is not None and position[below(i)] > position[i]]
    row = down[-1] if down else moving[0]
    others = [i for i in ids if i != row]
    index = others.index(below(row)) + 1 if down else others.index(above(row))
    return row, index + 1


class RowOrder(niri_state.State):
    """The rows and windows that niri reports, and the moves that follow from them.

    event() takes niri's events with the time they arrived and keeps the
    workspaces and windows as niri_state.State does; events it does not know
    change nothing, and one it cannot read raises KeyError or TypeError.
    use() takes the time of a key that counts. due() returns what has come
    due by a given time, plan() the move that it takes now, if any, and
    sent() records a move that niri has answered; nothing more comes due
    until niri reports it. A key and the check of the groups plan towards
    the same order, arranged() with the rows that leading() names leading
    their group and the rows that joins() names joining it at the top.
    Times are those of time.monotonic().
    """

    def __init__(self, log=report):
        self.log = log
        # Moves made by the group check since the most recent key input or
        # the last check that identified no work to be done.
        self.automatic = 0
        self.halted = False
        self.reset()

    def reset(self):
        """Forgets everything niri reported, for a new event stream."""
        self.clear()
        self.focus, self.focus_at = None, float('-inf')
        self.active, self.active_at = {}, {}
        self.pending = None
        # Whether the key in pending kept its focus for STEADY while niri
        # had not yet issued a report on the daemon's own move (see hold()),
        # and the key that came due in that way: its focus, its time, and
        # the time it came due.
        self.held = False
        self.excused = None
        self.settle_at = None
        self.names = None
        # The rows that lead their group, the most recent last: a row that
        # has been used once its first move has taken place, a prioritized
        # row that has come from another output with the focus, and a row
        # that has acquired the marker. Each remains noted until the rows of
        # its output reach the order sought. The value says whether the row
        # was prioritized at that time; one that has since shifted groups no
        # longer leads.
        self.front = {}
        # The output each row occupied when niri last reported it on one, and
        # the rows niri has since positioned on a different output without
        # the focus, with that output (see joins()). An arrival is only seen
        # in the report that shows it, so it remains recorded until the rows
        # of its output are in the order sought: placing the arriving rows
        # might involve several moves, and additional rows may arrive before
        # that.
        self.homes = {}
        self.arrived = {}
        # The move of its own that niri has not yet reported: its output,
        # the order of that output's rows it brings about, and the moment
        # when the wait for the report concludes. niri responds to a move
        # before reporting the rows altered by that move, so immediately
        # following the reply those rows known here still lack the move,
        # and a move planned on them could place a row where the subsequent
        # one must later move it away again. Nothing is planned until the
        # report arrives.
        self.unconfirmed = None

    def off(self):
        """Whether niri has no monitor at all: it then keeps every row on no output, in one list.

        Monitors that niri merely powers off keep their outputs, and their
        rows stay on them.
        """
        return any(w['output'] is None for w in self.workspaces.values())

    def reported(self, output, order):
        """Whether the rows niri reported on output show the move that leads to order: they stand in that order, apart from rows niri has added or removed since."""
        ids = [w['id'] for w in self.rows(output)]
        both = set(ids) & set(order)
        return [i for i in ids if i in both] == [i for i in order if i in both]

    def event(self, event, at):
        kind = niri_state.kind_of(event)
        if kind == 'WorkspacesChanged':
            self.settle_at = at + SETTLE
        focused = next((i for i, w in self.workspaces.items() if w['is_focused']), None)
        if not self.apply(event):
            return
        if kind == 'WorkspacesChanged':
            self.note_arrivals(focused)
        # First, the event is tracked, and only afterwards can a report
        # concerning the daemon's own move end the wait: hold() must judge the
        # key that the wait holds on the focus from before the report, since
        # niri reports a switch of rows occurring within the same refresh as
        # the move, precisely in the event that shows the move.
        self.track(at)
        if kind == 'WorkspacesChanged' and self.unconfirmed is not None and self.reported(*self.unconfirmed[:2]):
            self.unconfirmed = None

    def note_arrivals(self, focused):
        """Notes the rows that niri now reports on another output than the one it last reported them on.

        focused is the id of the row that niri reported as the focused one
        before this report, or None. A row that arrives as that row and is
        still the focused one came with the focus: move-workspace-to-monitor
        moves the focused row and keeps it focused. It is the row being
        worked in, so it counts as used at once and leads its group, the
        latest of the rows in front (see leading()), as a key in it would
        have it: a prioritized one at the end of the prioritized rows, any
        other at the front of the others. The rows that arrived
        without the focus join their group at the top (see joins()), among
        them the row that niri focuses on a monitor that comes back after
        all of them were gone, since none has the focus while there is none.

        While niri has no monitor, it keeps every row on no output; a row
        then keeps the output it was on, so that one that comes back there
        has not arrived, and one that comes back on another monitor has. A
        row first seen in this event stream has not arrived either.
        """
        homes = {}
        for i, w in self.workspaces.items():
            home = self.homes.get(i)
            if w['output'] is not None:
                if home is not None and home != w['output']:
                    if i != focused or not w['is_focused']:
                        self.arrived[i] = w['output']
                    else:
                        self.front.pop(i, None)
                        self.front[i] = prioritized(w['name'])
                home = w['output']
            homes[i] = home
        self.homes = homes
        self.arrived = {i: output for i, output in self.arrived.items() if i in homes}

    def track(self, at):
        """Notes when the focused window, its row or the active row of an output last changed."""
        self.hold(at)
        focus = next(((w['id'], w['workspace_id']) for w in self.windows.values() if w['is_focused']), None)
        if focus != self.focus:
            self.focus, self.focus_at = focus, at
        for w in self.workspaces.values():
            if w['is_active'] and self.active.get(w['output']) != w['id']:
                self.active[w['output']] = w['id']
                self.active_at[w['output']] = at

    def hold(self, at):
        """Notes, before what arrived at time at is tracked, that the key in pending has kept its focus for STEADY while niri has yet to report a move of the daemon's own.

        Such a key comes due only once the report is in, or the wait for it
        is over (see due()), and it counts as it would have without the
        wait: a switch of rows after its STEADY no longer cancels it, as long
        as that happens while the wait holds it. The report belongs to the
        wait, since niri reports a switch made along with the move in the
        same event (see event()), and so does what arrives after the report
        before the key comes due; what arrives later counts against the key.
        """
        if (self.pending is not None and self.unconfirmed is not None and not self.held
                and at >= self.pending[1] + STEADY and self.counts(*self.pending)):
            self.held = True

    def counts(self, focus, at):
        """Whether a key typed at time at with focus counts now: its row is still there, and neither the focus nor the active row of its output changed since the key."""
        row = self.workspaces.get(focus[1])
        return (row is not None and self.focus == focus and self.focus_at <= at
                and self.active_at.get(row['output'], float('-inf')) <= at)

    def use(self, at):
        """A key that counts arrived at time at; the row in focus moves once the focus has stayed for STEADY."""
        # While niri has no monitor, no row has the focus, and a key counts
        # for none, even if a monitor comes back right after it.
        if self.off() or self.focus is None:
            return
        row = self.workspaces.get(self.focus[1])
        if row is None:
            return
        if at - self.focus_at < STEADY or at - self.active_at.get(row['output'], float('-inf')) < STEADY:
            return
        if self.pending is None:
            self.pending = (self.focus, at)

    def timeout(self, now):
        """Seconds until something comes due, or None."""
        if self.unconfirmed is not None:
            return max(self.unconfirmed[2] - now, 0)
        settle = self.settle_at if self.ready() else None
        times = [t for t in (self.pending and self.pending[1] + STEADY, settle) if t is not None]
        return max(min(times) - now, 0) if times else None

    def due(self, now):
        """What has come due by now, one at a time: [('use', focus, at)] for a key, [('settle',)] for a check of the groups, or [].

        A key comes before a check, and nothing comes while niri has yet to
        report a move of its own: the next move has to be planned on the rows
        as the last one left them.

        The check waits until niri has sent the windows as well. The events
        are stamped when they arrive, and the main loop can get to them late
        (after waiting for the lock), so the time of a check can pass between
        niri's workspaces and its windows.
        """
        if self.unconfirmed is not None:
            if now < self.unconfirmed[2]:
                return []
            self.unconfirmed = None
        if self.pending is not None and now >= self.pending[1] + STEADY:
            focus, at = self.pending
            self.excused = (focus, at, now) if self.held else None
            self.pending, self.held = None, False
            return [('use', focus, at)]
        if self.settle_at is not None and now >= self.settle_at and self.ready():
            self.settle_at = None
            self.note_markers()
            if self.plan(('settle',)) is None:
                self.automatic, self.halted = 0, False
            elif self.automatic < 2 * len(self.workspaces) + 2:
                return [('settle',)]
            elif not self.halted:
                # Restoring the groups takes at most one move per row and
                # an additional move per row that gained the marker.
                # Exceeding this limit indicates that niri does not move
                # rows in the way this expects.
                self.halted = True
                self.log('the rows do not settle; no more moves of its own until a key is typed')
        return []

    def note_markers(self):
        """Notes the rows that gained the marker since the last check, which lead their group, and forgets the rows in front that lead no longer.

        A row that lost the marker needs no note. It now stands before or
        among the prioritized rows, or right behind them, and the check of
        the groups moves it behind them, which is the front of the others,
        while the prioritized rows behind it keep their place. A row in
        front that changed its group no longer leads, and once the rows of
        an output are in the order sought, the order they stand in says the
        same as the rows in front and the rows that arrived there, which are
        forgotten then: a row moved by hand within its group afterwards
        stays where it was put.
        """
        for i in self.gains():
            self.front.pop(i, None)
            self.front[i] = True
        self.names = {i: w['name'] for i, w in self.workspaces.items()}
        self.front = {i: marked for i, marked in self.front.items()
                      if i in self.workspaces and prioritized(self.workspaces[i]['name']) == marked}
        if self.off():
            return
        for output in {self.workspaces[i]['output'] for i in self.front} | set(self.arrived.values()):
            if regroup(self.rows(output), self.occupied(), self.leading(output), self.joins(output)) is None:
                self.front = {i: marked for i, marked in self.front.items()
                              if self.workspaces[i]['output'] != output}
                self.arrived = {i: there for i, there in self.arrived.items() if there != output}

    def gains(self):
        """The ids of the rows that gained the marker since the last check, in niri's order of the rows."""
        if self.names is None:
            return []
        return [i for i, w in self.workspaces.items()
                if i in self.names and prioritized(w['name']) and not prioritized(self.names[i])]

    def joins(self, output):
        """The rows on output that niri has put there from another output, without the focus, since its rows were last in the order sought: the prioritized ones among them join their group at the top.

        niri appends the rows of a monitor that goes away right before the
        last row of another one, and puts a row moved to another monitor
        right below the active row there, so such a row has not found its
        place among the rows used before. A prioritized row that stands below
        one without the marker for any other reason, moved there by hand or
        found there when the daemon starts, keeps the order of its group. A
        row that arrived and is typed into, or gains the marker, leads its
        group instead (see leading()), as does a prioritized row that came
        with the focus (see note_arrivals()).
        """
        return {i for i, there in self.arrived.items()
                if there == output and i in self.workspaces and self.workspaces[i]['output'] == output}

    def leading(self, output, row_id=None):
        """The rows that lead their group on output, the latest last: the rows in front, then row_id if given, then the rows that gained the marker since the last check, in niri's order of the rows, row_id among them if it is one.

        The check notes those gains in front after the rows that keys put
        there before it (see note_markers()), so a key that comes due before
        the check plans as the check will.
        """
        gained = self.gains()
        first = [i for i in self.front if i != row_id and i not in gained]
        if row_id is not None and row_id not in gained:
            first.append(row_id)
        return [i for i in first + gained if i in self.workspaces and self.workspaces[i]['output'] == output]

    def plan(self, intent):
        """The move that intent takes now: (row id, index), or None."""
        if not self.ready() or self.off():
            return None
        if intent[0] == 'use':
            _, focus, at = intent
            row = self.workspaces.get(focus[1])
            if row is None:
                return None
            if self.excused is not None and self.excused[:2] == (focus, at):
                # A key that the wait for niri's report held (see hold()):
                # what changed while it remained held does not count
                # against it, what changed since it came due does.
                since = self.excused[2]
                if self.focus_at > since or self.active_at.get(row['output'], float('-inf')) > since:
                    return None
            elif not self.counts(focus, at):
                return None
            output = row['output']
            return regroup(self.rows(output), self.occupied(), self.leading(output, row['id']), self.joins(output))
        if self.settle_at is not None:
            # The rows underwent another modification; the check remains pending
            # until they stabilize.
            return None
        for output in sorted({w['output'] for w in self.workspaces.values()}):
            move = regroup(self.rows(output), self.occupied(), self.leading(output), self.joins(output))
            if move is not None:
                return move
        return None

    def sent(self, intent, move, at):
        """Records move, made for intent, which niri answered at time at; until niri reports it, nothing comes due.

        niri takes the row out and puts it in at index - 1. Since no move of
        the daemon goes to the last place or above niri's empty top row, niri
        adds no row for it, so the order that the move leads to is known
        exactly here, apart from empty rows that niri removes on the way.
        """
        row_id, index = move
        output = self.workspaces[row_id]['output']
        order = [w['id'] for w in self.rows(output) if w['id'] != row_id]
        order.insert(index - 1, row_id)
        self.unconfirmed = (output, order, at + CONFIRM)
        if intent[0] == 'use':
            # The row that was typed into now leads its group, even amidst
            # any subsequent moves performed by the check: in rows that
            # are not in the correct order, getting it to its designated
            # place might require more than one move.
            row = self.workspaces.get(intent[1][1])
            if row is not None:
                self.front.pop(row['id'], None)
                self.front[row['id']] = prioritized(row['name'])
            self.automatic, self.halted = 0, False
        else:
            self.automatic += 1


class Daemon:
    """Runs RowOrder on niri's event stream and on the keys, and makes its moves.

    One thread reads the event stream, connecting again when niri drops it,
    and another one the keys from the session bus; both hand what they get to
    the main loop through a queue. key_event() is the handler for niri's
    KeyEvent signal; the tests call it directly.
    """

    def __init__(self, path, log=report):
        self.path = path
        self.log = log
        self.order = RowOrder(log)
        self.keys = Keys()
        self.keys_lock = threading.Lock()
        self.inbox = queue.Queue()
        self.gone = False

    def key_event(self, released, state, keysym, unichar, keycode, now=None):
        """Takes one KeyEvent (released, state, keysym, unichar, keycode) and passes on only when it counts."""
        now = time.monotonic() if now is None else now
        with self.keys_lock:
            used = self.keys.feed(released, state, keysym, unichar, now)
        if used:
            self.inbox.put(('use', None, now))

    def reset_keys(self):
        with self.keys_lock:
            self.keys.reset()

    def run(self, keyboard=True):
        """Runs until niri is gone; keyboard=False leaves the keys to key_event() calls."""
        threading.Thread(target=self.follow, daemon=True).start()
        if keyboard:
            threading.Thread(target=watch_keyboard, args=(self, self.log), daemon=True).start()
        while not self.gone:
            try:
                item = self.inbox.get(timeout=self.order.timeout(time.monotonic()))
            except queue.Empty:
                item = None
            if item is not None:
                self.dispatch(item)
            for intent in self.order.due(time.monotonic()):
                if not self.gone:
                    self.execute(intent)

    def follow(self):
        niri_state.follow(self.path, lambda event: self.inbox.put(('event', event, time.monotonic())),
                          ended=lambda: self.inbox.put(('reset', None, time.monotonic())))
        self.inbox.put(('gone', None, time.monotonic()))

    def dispatch(self, item):
        kind, payload, at = item
        if kind == 'event':
            try:
                self.order.event(payload, at)
            except niri_state.UNREADABLE as error:
                # A single malformed event must not end the daemon.
                self.log(niri_state.unreadable(payload, error))
        elif kind == 'use':
            self.order.use(at)
        elif kind == 'reset':
            self.order.reset()
        else:
            self.gone = True

    def drain(self):
        while True:
            try:
                item = self.inbox.get_nowait()
            except queue.Empty:
                return
            self.dispatch(item)

    def execute(self, intent):
        if self.order.plan(intent) is None:
            return
        try:
            lock = niri_state.take_lock(self.path)
        except OSError as error:
            self.log(f'cannot take the lock: {error}')
            return
        if lock is None:
            self.log(f'another helper kept the lock for {niri_state.LOCK_WAIT} s; the rows stay as they are')
            return
        try:
            # The helper that held the lock might have moved rows, and any
            # input received meanwhile could alter the move or make it
            # unnecessary.
            self.drain()
            move = None if self.gone else self.order.plan(intent)
            if move is None:
                return
            niri_state.ask(self.path, niri_state.move_to(*move))
            self.order.sent(intent, move, time.monotonic())
        except (OSError, ValueError) as error:
            self.log(f'cannot move a row: {error}')
        finally:
            os.close(lock)


def watch_keyboard(handler, log=report):
    """Passes the KeyEvents that niri sends to handler.key_event, watching again whenever the bus connection fails."""
    try:
        from jeepney import DBusAddress, HeaderFields, MatchRule, MessageType, new_method_call
        from jeepney.io.blocking import open_dbus_connection
    except ImportError:
        log('python-jeepney is missing, so no key counts')
        return
    monitor = DBusAddress(A11Y_PATH, bus_name=A11Y_NAME, interface=A11Y_KEYBOARD)
    # niri sends each watcher its KeyEvents as individual unicast signals,
    # arriving without requiring an AddMatch on the bus; this rule merely
    # distinguishes them from other messages on the connection. jeepney
    # performs a literal comparison of the sender, and signals carry niri's
    # unique name rather than the well-known name, so the sender is checked
    # against the reply to WatchKeyboard.
    rule = MatchRule(type='signal', path=A11Y_PATH, interface=A11Y_KEYBOARD, member='KeyEvent')
    # jeepney falls back to nothing when the variable is unset; libdbus and
    # sd-bus use this path in that case.
    address = (os.environ.get('DBUS_SESSION_BUS_ADDRESS')
               or f'unix:path={os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())}/bus')
    failures, said = 0, None
    while True:
        receiving = False
        try:
            # jeepney's filter keeps only the most recent message unless
            # provided with a queue of its own, which would cause it to
            # miss keys that niri transmits before its reply to
            # WatchKeyboard.
            with open_dbus_connection(address) as bus, bus.filter(rule, queue=collections.deque()) as events:
                try:
                    reply = bus.send_and_get_reply(new_method_call(monitor, 'WatchKeyboard'), timeout=WATCH_WAIT)
                except TimeoutError:
                    # jeepney's TimeoutError says nothing of itself.
                    raise ConnectionError(f'WatchKeyboard: no answer within {WATCH_WAIT} s') from None
                if reply.header.message_type == MessageType.error:
                    raise ConnectionError(f'WatchKeyboard: {reply.header.fields.get(HeaderFields.error_name)}')
                niri = reply.header.fields.get(HeaderFields.sender)
                handler.reset_keys()
                if said is not None:
                    log('watching the keyboard again')
                failures, said, receiving = 0, None, True
                while True:
                    message = bus.recv_until_filtered(events)
                    try:
                        fields = message.header.fields
                        if fields.get(HeaderFields.sender) == niri and fields.get(HeaderFields.signature) == 'buuuq':
                            handler.key_event(*message.body)
                    except Exception as error:
                        # Only the kind of error: its message might contain the
                        # key.
                        log(f'a key event failed: {type(error).__name__}')
                    finally:
                        # The event goes once it has been handed on. Kept until
                        # the next one, it would hold the key typed last for as
                        # long as nothing else is typed.
                        del message
        except Exception as error:
            failures += 1
            # Once keys are received, only a system-level error is quoted;
            # any other one could come from reading a key event. An error
            # without a text of its own is named by its kind.
            reason = type(error).__name__
            if not receiving or isinstance(error, OSError):
                reason = str(error) or reason
            text = f'cannot watch the keyboard: {reason}'
            if text != said:
                log(text)
                said = text
        # Outside the except clause, so that the error goes before the wait,
        # and with it what its frames hold of a message that was being read.
        time.sleep(RETRY[min(failures, len(RETRY)) - 1])


def notify(text):
    """Says why nothing changed: on stderr, and as a notification if notify-send is there."""
    report(text)
    if shutil.which('notify-send'):
        try:
            subprocess.run(['notify-send', '--app-name=Workspaces', 'Priority unchanged', html.escape(text, quote=False)],
                           capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass


def toggle_priority(path=None, notify=notify):
    """Adds the marker to the name of the focused row or takes it away; returns the exit status.

    A refusal refers to a row as the bar and the naming dialog do, by niri's
    index of it.
    """
    path = path or os.environ.get('NIRI_SOCKET')
    if not path:
        report('NIRI_SOCKET is not set')
        return 1
    try:
        workspaces = [niri_state.workspace(w) for w in niri_state.ask(path, 'Workspaces')['Workspaces']]
        row = next((w for w in workspaces if w['is_focused']), None)
        if row is None:
            return 1
        name = row['name']
        if not name:
            notify(f'Workspace {row["idx"]} has no name; only a named one can be prioritized (Super+N names it).')
            return 1
        new = name[len(MARKER):] if prioritized(name) else MARKER + name
        if not new:
            # A row named solely by its marker keeps no name without that
            # marker.
            niri_state.ask(path, niri_state.unset_name(row['id']))
            return 0
        # niri ignores a name that another row holds, comparing ASCII
        # letters without regard to case. The row's own name is never
        # the new one: it differs by the marker.
        holder = next((w for w in workspaces if w['name'] is not None and fold(w['name']) == fold(new)), None)
        if holder is not None:
            notify(f'Workspace {holder["idx"]} on {holder["output"]} is already called {holder["name"]}.')
            return 1
        niri_state.ask(path, niri_state.set_name(row['id'], new))
    except (OSError, ValueError, *niri_state.UNREADABLE) as error:
        report(f'cannot toggle the priority: {type(error).__name__}: {error}')
        return 1
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ['toggle-priority']:
        return toggle_priority()
    if argv:
        print('usage: row-order.py [toggle-priority]', file=sys.stderr)
        return 2
    path = os.environ.get('NIRI_SOCKET')
    if not path:
        report('NIRI_SOCKET is not set')
        return 1
    lock = niri_state.instance_lock('row-order', path)
    if lock is None:
        return 0
    # Before the first key can come.
    no_core_dump()
    try:
        Daemon(path).run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
