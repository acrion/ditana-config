"""Tests for row-order.py: python3 -B tests/test_row_order.py

The rules run as plain functions first. Then the daemon runs against the
stand-in for niri of niri_stand_in.py, with key events handed straight to the
daemon's handler, where niri's D-Bus signal would arrive. The last group
runs the keyboard watch on a private D-Bus bus against a stand-in for niri's
accessibility interface; it needs dbus-daemon and python-jeepney.

Most layouts are those of two monitors with empty-workspace-above-first, so
that each output has an empty row at the top and one at the bottom. Ditana
leaves that option off, and a user can turn it on, for one output alone as
well. A test that depends on the top row says so.
"""

import contextlib
import doctest
import functools
import importlib.util
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from unittest import mock

# Imported first: it keeps the tests away from the session of the user.
import niri_stand_in
from niri_stand_in import FakeNiri, run, wait_for, win, ws
import niri_state

ro = niri_stand_in.load('row-order.py')
SCRIPT = os.path.join(niri_stand_in.HELPERS, 'row-order.py')

A, SPACE = 0x61, 0x20
RETURN, KP_ENTER, BACKSPACE, DELETE, TAB, LEFT_TAB = 0xff0d, 0xff8d, 0xff08, 0xffff, 0xff09, 0xfe20
ESCAPE, LEFT, PAGE_UP, PAGE_DOWN, F2 = 0xff1b, 0xff51, 0xff55, 0xff56, 0xffbf
SHIFT_L, SHIFT_R, CONTROL_L, CONTROL_R, ALT_L, ALT_R = 0xffe1, 0xffe2, 0xffe3, 0xffe4, 0xffe9, 0xffea
SUPER_L, SUPER_R = 0xffeb, 0xffec
SHIFT_MASK, CONTROL_MASK, MOD1, MOD3, MOD5 = 0x1, 0x4, 0x8, 0x20, 0x80


def load_tests(loader, tests, ignore):
    tests.addTests(doctest.DocTestSuite(ro))
    return tests


# Each output's rows according to niri's order: (id, name, window ids). The
# rows with the ids 10 and 15, as well as 20 and 22, represent niri's empty
# rows positioned at the top and at the bottom; DITANA has none at the top.
OUTPUTS = {
    'DP-1': [(10, None, []), (11, 'mail', [101]), (12, 'notes', [102]), (13, None, [103]),
             (14, 'build', [104]), (15, None, [])],
    'HDMI-A-1': [(20, None, []), (21, None, [201]), (23, None, [203]), (22, None, [])],
}
ACTIVE = {'DP-1': 12, 'HDMI-A-1': 21}
FOCUS = 102


def marked(outputs, *ids):
    """outputs with the marker in front of the names of the rows ids."""
    return {o: [(i, ro.MARKER + n if i in ids else n, w) for i, n, w in rows] for o, rows in outputs.items()}


def reordered(outputs, output, *ids):
    """outputs with the rows of output in the order ids."""
    rows = {row[0]: row for row in outputs[output]}
    return dict(outputs, **{output: [rows[i] for i in ids]})


# The rows mail and build in front are prioritized, as the daemon keeps them.
PRIORITIZED = reordered(marked(OUTPUTS, 11, 14), 'DP-1', 10, 11, 14, 12, 13, 15)
# The same without empty-workspace-above-first, as Ditana configures niri.
DITANA = {output: rows[1:] for output, rows in OUTPUTS.items()}


def layout(outputs, active, focus):
    """niri's workspaces and windows for outputs, with the row active on each output and the focused window."""
    workspaces, windows = [], []
    focused_row = next((i for rows in outputs.values() for i, _, w in rows if focus in w), None)
    # The window currently in focus is always situated within the active
    # row of its associated output.
    active = dict(active, **{o: focused_row for o, rows in outputs.items() if any(r[0] == focused_row for r in rows)})
    for output, rows in outputs.items():
        for idx, (i, name, ids) in enumerate(rows, 1):
            active_here = active.get(output) == i
            workspaces.append(ws(i, idx, output, name, active_here, active_here and i == focused_row))
            windows += [win(w, i, w == focus) for w in ids]
    return workspaces, windows


def order_after(outputs=OUTPUTS, active=ACTIVE, focus=FOCUS, at=0.0):
    """A RowOrder that has seen niri's first burst at time at."""
    order = ro.RowOrder(log=[].append)
    workspaces, windows = layout(outputs, active, focus)
    order.event({'WorkspacesChanged': {'workspaces': workspaces}}, at)
    order.event({'WindowsChanged': {'windows': windows}}, at)
    return order


def reconnected(order, at, niri=None):
    """What the daemon does once it has connected again at at after niri ended the event stream: it forgets the old stream (Daemon.dispatch() calls RowOrder.reset()) and takes the first burst of the new one.

    niri is a RowOrder that has seen everything niri reported, standing for
    the rows and windows niri has now; by default order itself, for a niri
    that changed nothing after the end of the old stream.
    """
    niri = order if niri is None else niri
    workspaces = [dict(w) for w in niri.workspaces.values()]
    windows = [dict(w) for w in niri.windows.values()]
    order.reset()
    order.event({'WorkspacesChanged': {'workspaces': workspaces}}, at)
    order.event({'WindowsChanged': {'windows': windows}}, at)


def renamed(order, at, **names):
    """niri's WorkspacesChanged after renaming rows (ws12='★ notes')."""
    workspaces = [dict(w) for w in order.workspaces.values()]
    for w in workspaces:
        w['name'] = names.get(f'ws{w["id"]}', w['name'])
    order.event({'WorkspacesChanged': {'workspaces': workspaces}}, at)


def line(*tokens):
    """One output's rows for top_row, target and regroup.

    T and B are niri's empty rows, Pn a prioritized row and On another one;
    each P and O row holds a window.
    """
    rows = [{'id': t, 'idx': i, 'name': ro.MARKER + t if t[0] == 'P' else None} for i, t in enumerate(tokens, 1)]
    return rows, {t for t in tokens if t[0] in 'PO'}


def moved(tokens, row, index):
    """tokens after niri's MoveWorkspaceToIndex: out, then in at index - 1, clamped to the last place."""
    tokens = list(tokens)
    tokens.insert(min(max(index - 1, 0), len(tokens) - 1), tokens.pop(tokens.index(row)))
    return tokens


def regrouped(tokens, first=(), joining=()):
    """The orders that regroup passes through, move after move, from tokens to the last, and the moves it takes.

    joining are the P rows that join their group at its top, the same for
    every move, as the daemon keeps the rows that arrived from another
    output until the rows are in order.
    """
    orders, moves = [list(tokens)], []
    while (move := ro.regroup(*line(*orders[-1]), first, joining)) is not None:
        moves.append(move)
        orders.append(moved(orders[-1], *move))
        assert len(moves) <= len(tokens), moves
    return orders, moves


def sought(tokens, first=(), joining=()):
    """tokens (T first) in the order the moves should reach, spelled out apart from arranged().

    The P rows come first and then the others. The P rows in joining that
    do not lead come first among the P rows, in their order. The rows in
    first lead their group from where the two groups meet: at the end of
    the P rows, the latest last, and at the front of the others, the latest
    first. The rest keep their order.
    """
    rest = [t for t in tokens[1:] if t not in first]
    p_rows = [t for t in rest if t[0] == 'P']
    return (tokens[:1] + [t for t in p_rows if t in joining] + [t for t in p_rows if t not in joining]
            + [t for t in first if t[0] == 'P'] + [t for t in reversed(first) if t[0] != 'P']
            + [t for t in rest if t[0] != 'P'])


def subsets(items):
    """Every subset of items, the empty one first."""
    return itertools.chain.from_iterable(itertools.combinations(items, n) for n in range(len(items) + 1))


def fewest(tokens, goal):
    """The fewest moves from tokens to goal: one for each row outside the longest run already in goal's order."""
    rank = [goal.index(t) for t in tokens]
    run = []
    for j, r in enumerate(rank):
        run.append(1 + max((run[k] for k in range(j) if rank[k] < r), default=0))
    return len(tokens) - max(run, default=0)


def after_move(order, move, at, switched=None):
    """niri's WorkspacesChanged at at after MoveWorkspaceToIndex, for a move that adds no row: out, then in at index - 1.

    switched is a row that niri switched to in the same refresh as the move
    (Mod+Page_Up, say): the WorkspacesChanged then shows it as the active row
    of its output and as the focused row (ipc_refresh_workspaces in
    src/ipc/server.rs), and the window that gets the focus follows in a
    WindowFocusChanged of its own.
    """
    row_id, index = move
    output = order.workspaces[row_id]['output']
    ids = [w['id'] for w in order.rows(output)]
    assert 2 <= index < len(ids), move
    ids.insert(index - 1, ids.pop(ids.index(row_id)))
    workspaces = [dict(w, idx=ids.index(w['id']) + 1) if w['output'] == output else dict(w)
                  for w in order.workspaces.values()]
    if switched is not None:
        there = order.workspaces[switched]['output']
        for w in workspaces:
            if w['output'] == there:
                w['is_active'] = w['id'] == switched
            w['is_focused'] = w['id'] == switched
    order.event({'WorkspacesChanged': {'workspaces': workspaces}}, at)


def switch_rows(order, row_id, window, at):
    """niri's events at at for Mod+Page_Up and the like in a refresh of their own: row_id becomes the active and focused row, window gets the focus."""
    order.event({'WorkspaceActivated': {'id': row_id, 'focused': True}}, at)
    order.event({'WindowFocusChanged': {'id': window}}, at)


def unplugged(order, output, at):
    """niri's WorkspacesChanged at at once output has gone: its rows that hold windows or have a name come to the other output, right before that one's last row.

    That is remove_output in src/layout/mod.rs and append_workspaces in
    src/layout/monitor.rs at a8562a1. The rows keep their order and their
    windows, the other output keeps its active row, and clean_up_workspaces
    removes the empty unnamed rows there that are neither the first, the
    last nor the active one. If output had the focus, the other one is the
    focused monitor now, and its active row the focused row; the window that
    gets the focus follows in a WindowFocusChanged of its own.
    """
    occupied = order.occupied()
    focused = any(w['is_focused'] for w in order.rows(output))
    came = [dict(w, is_active=False, is_focused=False) for w in order.rows(output)
            if w['id'] in occupied or w['name'] is not None]
    other, = {w['output'] for w in order.workspaces.values()} - {output}
    rows = [dict(w, is_focused=w['is_active']) if focused else w for w in order.rows(other)]
    rows = rows[:-1] + [dict(w, output=other) for w in came] + rows[-1:]
    rows = [w for n, w in enumerate(rows) if n in (0, len(rows) - 1) or w['is_active']
            or w['id'] in occupied or w['name'] is not None]
    order.event({'WorkspacesChanged': {'workspaces': [dict(w, idx=n) for n, w in enumerate(rows, 1)]}}, at)


def swapped(order, up, at):
    """niri's WorkspacesChanged at at after Mod+Shift+Page_Up (up) or Mod+Shift+Page_Down on the focused row, one between the first and the last.

    move_workspace_up and move_workspace_down in src/layout/monitor.rs at
    a8562a1 swap the active row with the one above or below it, and it
    stays the active and focused row; niri adds no row for that.
    """
    row_id = next(w['id'] for w in order.workspaces.values() if w['is_focused'])
    ids = [w['id'] for w in order.rows(order.workspaces[row_id]['output'])]
    after_move(order, (row_id, ids.index(row_id) + (0 if up else 2)), at)


def moved_to(order, row_id, output, at):
    """niri's WorkspacesChanged at at after it moved the row row_id to output: niri msg action move-workspace-to-monitor, which moves the focused row, or with --reference any row.

    That is move_workspace_to_output_by_id in src/layout/mod.rs at a8562a1.
    The row leaves its output, where the row above it becomes the active one
    if it was that, and comes in right below the active row of output. The
    focused row keeps the focus (activate): it becomes the active row of
    output, which becomes the focused monitor, and its window stays the
    focused one, so niri reports nothing about the windows.
    clean_up_workspaces then removes the empty unnamed rows on both that are
    neither the first, the last nor the active one.
    """
    occupied = order.occupied()
    source = order.workspaces[row_id]['output']
    focused = order.workspaces[row_id]['is_focused']
    left = order.rows(source)
    position = [w['id'] for w in left].index(row_id)
    assert 0 < position < len(left) - 1, row_id
    row = dict(left.pop(position), output=output, is_active=focused)
    if order.workspaces[row_id]['is_active']:
        left[position - 1] = dict(left[position - 1], is_active=True)
    rows = order.rows(output)
    active = next(n for n, w in enumerate(rows) if w['is_active'])
    if focused:
        rows[active] = dict(rows[active], is_active=False)
    # insert_workspace does not put a row after the last one.
    rows.insert(min(active + 1, len(rows) - 1), row)
    workspaces = []
    for rows in (left, rows):
        rows = [w for n, w in enumerate(rows) if n in (0, len(rows) - 1) or w['is_active']
                or w['id'] in occupied or w['name'] is not None]
        workspaces += [dict(w, idx=n) for n, w in enumerate(rows, 1)]
    others = [dict(w) for w in order.workspaces.values() if w['output'] not in (source, output)]
    order.event({'WorkspacesChanged': {'workspaces': workspaces + others}}, at)


def monitors_gone(order, first, at):
    """niri's WorkspacesChanged at at once both monitors went in one refresh, first before the other: every row that holds windows or has a name, on no output.

    remove_output in src/layout/mod.rs at a8562a1 puts the rows of first
    right before the last row of the other monitor, as unplugged() does,
    and then keeps the rows of the last one in one list (into_workspaces in
    src/layout/monitor.rs), where none is active or focused.
    """
    occupied = order.occupied()
    other, = {w['output'] for w in order.workspaces.values()} - {first}
    rows = order.rows(other)[:-1] + order.rows(first) + order.rows(other)[-1:]
    kept = [w for w in rows if w['id'] in occupied or w['name'] is not None]
    order.event({'WorkspacesChanged': {'workspaces': [dict(w, idx=n, output=None, is_active=False, is_focused=False)
                                                      for n, w in enumerate(kept, 1)]}}, at)


def last_monitor_gone(order, at):
    """niri's WorkspacesChanged at at once the only monitor left went as well (niri msg output X off for the last one): its rows that hold windows or have a name, on no output.

    remove_output in src/layout/mod.rs at a8562a1 keeps the rows of the last
    monitor in one list, in their order (into_workspaces in
    src/layout/monitor.rs), where none is active or focused.
    """
    occupied = order.occupied()
    output, = {w['output'] for w in order.workspaces.values()}
    kept = [w for w in order.rows(output) if w['id'] in occupied or w['name'] is not None]
    order.event({'WorkspacesChanged': {'workspaces': [dict(w, idx=n, output=None, is_active=False, is_focused=False)
                                                      for n, w in enumerate(kept, 1)]}}, at)


def monitor_back(order, output, active, at):
    """niri's WorkspacesChanged at at once output came back as the only monitor, with the row active the active and focused one.

    add_output in src/layout/mod.rs at a8562a1 puts every row there in its
    order, and Monitor::new in src/layout/monitor.rs adds a new empty row
    above them and another one below.
    """
    fresh = max(order.workspaces) + 1
    rows = ([ws(fresh, 0, output)] + sorted(order.workspaces.values(), key=lambda w: w['idx'])
            + [ws(fresh + 1, 0, output)])
    order.event({'WorkspacesChanged': {'workspaces': [
        dict(w, idx=n, output=output, is_active=w['id'] == active, is_focused=w['id'] == active)
        for n, w in enumerate(rows, 1)]}}, at)


def monitor_beside(order, output, ids, active, at):
    """niri's WorkspacesChanged at at once output came back beside the monitor that holds every row: the rows ids go back to it, and the row active becomes its active one.

    add_output in src/layout/mod.rs at a8562a1 takes the rows whose original
    output is output from the other monitor (ids, rows that hold windows
    here), where the active row stays the same, as does the focus: the
    focused monitor is still the other one. Monitor::new in
    src/layout/monitor.rs then adds a new empty row above them and another
    one below.
    """
    fresh = max(order.workspaces) + 1
    other, = {w['output'] for w in order.workspaces.values()}
    assert set(ids) <= order.occupied(), ids
    there = order.rows(other)
    back = ([ws(fresh, 0, output)] + [dict(w, output=output, is_active=w['id'] == active, is_focused=False)
                                      for w in there if w['id'] in ids] + [ws(fresh + 1, 0, output)])
    stay = [dict(w) for w in there if w['id'] not in ids]
    order.event({'WorkspacesChanged': {'workspaces': [dict(w, idx=n) for rows in (stay, back)
                                                      for n, w in enumerate(rows, 1)]}}, at)


def settled(order, at):
    """Runs the checks of the groups from at on, each move answered at once and reported 0.01 s later, until one finds nothing to do: their moves."""
    moves = []
    while (intents := order.due(at)) and (move := order.plan(intents[0])) is not None:
        order.sent(intents[0], move, at)
        reported = at + 0.01
        after_move(order, move, reported)
        moves.append(move)
        at = reported + ro.SETTLE
    return moves


def row_ids(order, output='DP-1'):
    """The ids of the rows on output, in niri's order."""
    return [w['id'] for w in order.rows(output)]


# What a niri-git could transmit instead of a value: values of every
# JSON type, the one niri-ipc assigns to the field among them.
OTHERS = (None, True, False, 0, -1, 2 ** 70, 1.5, '', 'x', [], [1], [[1, {}]], {}, {'a': 1})


def niri_events():
    """One event of each kind niri sends, as it sends it for PRIORITIZED with the focus on 13: the burst first, then the changes."""
    workspaces, windows = layout(PRIORITIZED, ACTIVE, 103)
    return [{'WorkspacesChanged': {'workspaces': workspaces}}, {'WindowsChanged': {'windows': windows}},
            {'KeyboardLayoutsChanged': {'keyboard_layouts': {'names': ['custom'], 'current_idx': 0}}},
            {'OverviewOpenedOrClosed': {'is_open': False}}, {'ConfigLoaded': {'failed': False}},
            {'CastsChanged': {'casts': []}}, {'TouchpadToggled': {'on': True}},
            {'WorkspaceActivated': {'id': 12, 'focused': True}},
            {'WorkspaceActiveWindowChanged': {'workspace_id': 12, 'active_window_id': 102}},
            {'WorkspaceUrgencyChanged': {'id': 14, 'urgent': True}},
            {'WindowOpenedOrChanged': {'window': win(105, 12, focused=True)}},
            {'WindowClosed': {'id': 103}}, {'WindowFocusChanged': {'id': 102}},
            {'WindowFocusTimestampChanged': {'id': 103, 'focus_timestamp': {'secs': 5, 'nanos': 7}}},
            {'WindowUrgencyChanged': {'id': 104, 'urgent': True}},
            {'WindowLayoutsChanged': {'changes': [[103, {'pos_in_scrolling_layout': [1, 1]}]]}},
            {'KeyboardLayoutSwitched': {'idx': 0}},
            {'CastStartedOrChanged': {'cast': {'stream_id': 3, 'session_id': 1}}}, {'CastStopped': {'stream_id': 3}}]


def damaged(events):
    """(label, event) for each of events with one value, at any depth, replaced by each of OTHERS, or one field of an object dropped or renamed; label says which."""
    def variants(value, path):
        for other in OTHERS:
            yield f'{path} = {other!r}', other
        if isinstance(value, dict):
            for key in value:
                rest = {k: v for k, v in value.items() if k != key}
                yield f'{path}.{key} dropped', rest
                yield f'{path}.{key} renamed', dict(rest, **{key + '_': value[key]})
                for label, inner in variants(value[key], f'{path}.{key}'):
                    yield label, dict(value, **{key: inner})
        elif isinstance(value, list):
            for i, item in enumerate(value):
                for label, inner in variants(item, f'{path}[{i}]'):
                    yield label, value[:i] + [inner] + value[i + 1:]

    for event in events:
        (kind, body), = event.items()
        for label, inner in variants(body, kind):
            yield label, {kind: inner}


def unreadable_fields(order):
    """What plan() reads from order's rows and windows that lacks niri-ipc's type, one finding each."""
    none = type(None)
    expected = [(order.workspaces, (('id', (int,)), ('idx', (int,)), ('name', (str, none)), ('output', (str, none)),
                                    ('is_active', (bool,)), ('is_focused', (bool,)))),
                (order.windows, (('id', (int,)), ('workspace_id', (int, none)), ('is_focused', (bool,))))]
    problems = []
    for records, fields in expected:
        for key, record in records.items():
            if type(key) is not int:
                problems.append(f'{key!r} as an id')
            problems += [f'{key!r}: {field} = {record.get(field, "missing")!r}' for field, types in fields
                         if field not in record or type(record[field]) not in types]
    return problems


class KeysTest(unittest.TestCase):
    def setUp(self):
        self.keys = ro.Keys()
        self.now = 100.0

    def press(self, keysym, unichar=0, state=0, after=0.01):
        self.now += after
        return self.keys.feed(False, state, keysym, unichar, self.now)

    def release(self, keysym, unichar=0, state=0, after=0.01):
        self.now += after
        return self.keys.feed(True, state, keysym, unichar, self.now)

    def test_a_character_counts_when_pressed_not_when_released(self):
        # One keystroke corresponds to one use; its release must not be counted
        # a second time.
        self.assertTrue(self.press(A, A))
        self.assertFalse(self.release(A, A))

    def test_a_super_combination_does_not_count(self):
        # Super with a letter is one of niri's binds, not used for typing
        # within a window.
        self.assertFalse(self.press(SUPER_L))
        self.assertFalse(self.press(A, A, state=ro.MOD4))

    def test_altgr_and_mod3_type_characters(self):
        # AltGr is Mod5, and Mod3 selects the fifth level of layouts such as
        # Neo. Both generate characters like @ and must not be taken for
        # Super.
        self.assertTrue(self.press(0x40, 0x40, state=MOD5))
        self.assertTrue(self.press(A, A, state=MOD3))

    def test_editing_keys_count(self):
        # They edit text, but xkb supplies them with a control character
        # or none, and Delete gives 0x7f, which is not a printable
        # character.
        for keysym, unichar in ((RETURN, 0x0d), (KP_ENTER, 0x0d), (BACKSPACE, 0x08), (DELETE, 0x7f),
                                (TAB, 0x09), (LEFT_TAB, 0)):
            with self.subTest(keysym=hex(keysym)):
                self.assertTrue(self.press(keysym, unichar))
                self.release(keysym, unichar)

    def test_ctrl_8_does_not_count_although_its_character_is_del(self):
        # xkb turns Ctrl+8 into DEL (0x7f), a control character; only the
        # Delete key itself counts with it.
        self.press(CONTROL_L)
        self.assertFalse(self.press(0x38, 0x7f, state=CONTROL_MASK))

    def test_navigation_keys_do_not_count(self):
        # Escape, arrow keys, page navigation, and function keys
        # navigate without typing.
        for keysym, unichar in ((ESCAPE, 0x1b), (LEFT, 0), (PAGE_UP, 0), (PAGE_DOWN, 0), (F2, 0)):
            with self.subTest(keysym=hex(keysym)):
                self.assertFalse(self.press(keysym, unichar))
                self.release(keysym, unichar)

    def test_a_lone_ctrl_alt_or_super_tap_does_not_count(self):
        # Modifiers on their own produce no character output, and only a
        # Shift tap counts. A tap is registered at the moment it is
        # released, so that is the point of verification: a Ctrl+click or
        # Ctrl+scroll in the browser appears as an isolated Ctrl tap.
        for keysym, mask in ((CONTROL_L, CONTROL_MASK), (CONTROL_R, CONTROL_MASK), (ALT_L, MOD1), (ALT_R, MOD1),
                             (SUPER_L, ro.MOD4), (SUPER_R, ro.MOD4)):
            with self.subTest(keysym=hex(keysym)):
                self.assertFalse(self.press(keysym))
                self.assertFalse(self.release(keysym, state=mask))

    def test_ctrl_with_a_letter_does_not_count(self):
        # xkb turns Ctrl+C into the control character 0x03, so
        # shortcuts like copy and paste are not typing.
        self.press(CONTROL_L)
        self.assertFalse(self.press(0x63, 0x03, state=CONTROL_MASK))

    def test_space_counts(self):
        # The lowest printable character, located at the edge of
        # the rule.
        self.assertTrue(self.press(SPACE, SPACE))

    def test_a_shift_tap_counts_when_shift_is_released(self):
        # A tap is considered a use of a row that is accessed solely
        # through reading or via the mouse, and it positions that row as a
        # key would: either at the end of the prioritized rows or at the
        # front of the others. It is counted at the moment of release, once
        # it has been confirmed to be a tap.
        self.assertFalse(self.press(SHIFT_L))
        self.assertTrue(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_the_right_shift_key_taps_too(self):
        # Either hand can be positioned on the mouse.
        self.press(SHIFT_R)
        self.assertTrue(self.release(SHIFT_R, state=SHIFT_MASK))

    def test_shift_held_longer_than_a_second_is_no_tap(self):
        # Shift held during a reading phase, or while using the mouse for
        # selection, is not meant to put the row as a key would.
        self.press(SHIFT_L)
        self.assertFalse(self.release(SHIFT_L, state=SHIFT_MASK, after=1.01))

    def test_shift_released_within_a_second_is_a_tap(self):
        # The limit is one second, not less: a tap need not be hurried.
        self.press(SHIFT_L)
        self.assertTrue(self.release(SHIFT_L, state=SHIFT_MASK, after=0.99))

    def test_shift_with_a_character_is_no_tap(self):
        # Shift+a registers a single count, via the character; the release
        # of Shift must not contribute another count.
        self.press(SHIFT_L)
        self.assertTrue(self.press(0x41, 0x41, state=SHIFT_MASK))
        self.release(0x41, 0x41, state=SHIFT_MASK)
        self.assertFalse(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_shift_released_before_the_letter_it_shifted_is_no_tap(self):
        # Fast typing frequently releases Shift before the letter; the letter
        # has already been counted, and Shift did not function as a tap.
        self.press(SHIFT_L)
        self.assertTrue(self.press(0x41, 0x41, state=SHIFT_MASK))
        self.assertFalse(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_shift_pressed_while_another_key_is_down_is_no_tap(self):
        # Ctrl followed by Shift initiates a shortcut, such as Ctrl+Shift+V.
        self.press(CONTROL_L)
        self.press(SHIFT_L, state=CONTROL_MASK)
        self.assertFalse(self.release(SHIFT_L, state=CONTROL_MASK | SHIFT_MASK))

    def test_shift_with_super_down_is_no_tap(self):
        # Super+Shift starts one of niri's binds. The mask tells that Super is
        # pressed, even when its press occurred before the daemon began to
        # monitor the keys.
        self.assertFalse(self.press(SHIFT_L, state=ro.MOD4))
        self.assertFalse(self.release(SHIFT_L, state=ro.MOD4 | SHIFT_MASK))

    def test_a_key_pressed_and_released_during_shift_spoils_the_tap(self):
        # A Shift press accompanied by a Ctrl press and release within was used
        # as a modifier.
        self.press(SHIFT_L)
        self.press(CONTROL_L, state=SHIFT_MASK)
        self.release(CONTROL_L, state=SHIFT_MASK | CONTROL_MASK)
        self.assertFalse(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_a_release_of_another_key_during_shift_spoils_the_tap(self):
        # A key pressed before the daemon's observation may be released while
        # Shift is active; that is no longer a solitary Shift.
        self.press(SHIFT_L)
        self.assertFalse(self.release(A, A, state=SHIFT_MASK))
        self.assertFalse(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_a_release_without_its_press_does_not_spoil_the_next_tap(self):
        # A key might be depressed when the daemon starts; its release
        # is received without a prior press and must not leave the
        # count below zero.
        self.release(A, A)
        self.press(SHIFT_L)
        self.assertTrue(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_a_pause_forgets_a_release_that_never_came(self):
        # niri might fail to detect a release, around a VT switch, for
        # instance. Without this, the key would remain considered held
        # indefinitely, preventing any tap from functioning.
        self.press(CONTROL_L)
        self.press(SHIFT_L, after=ro.IDLE + 1)
        self.assertTrue(self.release(SHIFT_L, state=SHIFT_MASK))

    def test_a_short_pause_keeps_a_key_down(self):
        # A key held for a few seconds remains engaged; Shift then is not
        # registered as a tap.
        self.press(CONTROL_L)
        self.press(SHIFT_L, state=CONTROL_MASK, after=ro.IDLE - 1)
        self.assertFalse(self.release(SHIFT_L, state=CONTROL_MASK | SHIFT_MASK))


class TargetTest(unittest.TestCase):
    """The move a key makes: regroup() with the row typed into as the latest row in front."""

    def used(self, tokens, row):
        return ro.regroup(*line(*tokens), [row])

    def test_a_prioritized_row_goes_to_the_end_of_the_prioritized_rows(self):
        # Typically, one goes from row to row using Mod+Page_Up and
        # Mod+Page_Down. The row most recently typed into within the
        # prioritized group therefore stands at the end of its group, right
        # above the other row last typed into, one step away from it; the
        # first row of the prioritized group also moves there.
        self.assertEqual(self.used(('T', 'P1', 'O1', 'P2', 'B'), 'P2'), ('P2', 3))
        self.assertEqual(self.used(('T', 'P1', 'P2', 'O1', 'B'), 'P1'), ('P1', 3))

    def test_a_lone_prioritized_row_goes_to_the_first_index_after_the_top_row(self):
        # With no further prioritized row, the group's end coincides with its
        # front. Index 1 represents niri's empty top row, which stays
        # permanently positioned at the top.
        self.assertEqual(self.used(('T', 'O1', 'O2', 'P1', 'B'), 'P1'), ('P1', 2))

    def test_another_row_goes_behind_the_prioritized_rows(self):
        # It must not come before them, no matter where it was.
        self.assertEqual(self.used(('T', 'P1', 'P2', 'O1', 'O2', 'B'), 'O2'), ('O2', 4))
        self.assertEqual(self.used(('T', 'O1', 'P1', 'P2', 'B'), 'O1'), ('O1', 4))

    def test_without_prioritized_rows_another_row_goes_to_two(self):
        # The plain case: the row typed into last appears at the beginning.
        self.assertEqual(self.used(('T', 'O1', 'O2', 'B'), 'O2'), ('O2', 2))

    def test_without_an_empty_top_row_the_front_is_index_one(self):
        # Without empty-workspace-above-first, the first row remains an ordinary
        # one.
        self.assertEqual(self.used(('O1', 'P1', 'O2', 'B'), 'P1'), ('P1', 1))
        self.assertEqual(self.used(('P1', 'O1', 'O2', 'B'), 'O2'), ('O2', 2))

    def test_a_named_empty_row_at_the_top_is_an_ordinary_row(self):
        # Only a row that is empty and unnamed belongs to niri; a named
        # row maintains its position even without windows.
        rows, occupied = line('O1', 'P1', 'B')
        rows[0]['name'], occupied = 'later', {'P1'}
        self.assertEqual(ro.regroup(rows, occupied, ['P1']), ('P1', 1))

    def test_a_row_left_in_front_of_the_prioritized_ones_goes_behind_the_used_row(self):
        # A new row stays at index 2 when the action intended to place it
        # behind the prioritized rows fails to execute. A key within a row
        # located behind them then moves the new row behind the used one,
        # accomplished in a single move. Moving the used row instead, to the
        # index immediately following two prioritized rows, would put it
        # between them here, and the check would revert it.
        self.assertEqual(self.used(('T', 'ON', 'P1', 'P2', 'OA', 'B'), 'OA'), ('ON', 5))

    def test_any_order_with_rows_in_front_takes_the_fewest_moves_to_one_order(self):
        # A key can arrive even when the rows are not in order, and a row
        # that has acquired the marker might still be leading its group. From
        # any arrangement of up to six rows, with one or two of them noted as
        # leading and any of the other prioritized rows noted as arrived from
        # another monitor, the moves achieve the configuration in which the
        # leading rows lead their group starting at the point where the two
        # groups meet, the most recent ones positioned nearest to it, the
        # arrived ones integrated into their group at the top, and the
        # remaining rows retain their current order. These moves employ the
        # fewest possible steps, never bring any row to index 1 or to the
        # final position, and leave the desired order sought as it was
        # following each move, so that a check performed in between --
        # working from the same leading and arrived rows -- cannot undo any
        # of them.
        for n in range(1, 7):
            for marks in itertools.product((False, True), repeat=n):
                rows = [('P' if m else 'O') + str(i) for i, m in enumerate(marks)]
                tokens = ['T'] + rows + ['B']
                for first in itertools.chain(itertools.permutations(rows, 1), itertools.permutations(rows, 2)):
                    for joining in subsets([t for t in rows if t[0] == 'P' and t not in first]):
                        with self.subTest(order=tokens, first=first, joining=joining):
                            orders, moves = regrouped(tokens, first, joining)
                            goal = sought(tokens, first, joining)
                            self.assertEqual(orders[-1], goal)
                            self.assertEqual(len(moves), fewest(tokens, goal))
                            self.assertTrue(all(2 <= index < len(tokens) for _, index in moves))
                            self.assertTrue(all(sought(order, first, joining) == goal for order in orders))


class RegroupTest(unittest.TestCase):
    def test_rows_in_order_are_left_alone(self):
        # The typical scenario following each key; nothing may be sent.
        self.assertIsNone(ro.regroup(*line('T', 'P1', 'P2', 'O1', 'O2', 'B')))

    def test_a_new_row_at_index_two_moves_behind_the_prioritized_rows(self):
        # niri puts the row there upon a column entering the empty row
        # situated at the top.
        self.assertEqual(ro.regroup(*line('T', 'O3', 'P1', 'P2', 'O1', 'O2', 'B')), ('O3', 4))

    def test_a_prioritized_row_behind_the_others_moves_up_to_the_end_of_its_group(self):
        # Moved there by hand or found there when the daemon starts, it
        # maintains its position within the order of its group.
        self.assertEqual(ro.regroup(*line('T', 'P1', 'O1', 'O2', 'P2', 'B')), ('P2', 3))

    def test_a_prioritized_row_that_arrived_behind_the_others_joins_its_group_at_the_top(self):
        # niri puts a row that comes over from another monitor behind the
        # others, and nobody typed into it here: it becomes part of the
        # prioritized rows among those used the longest ago, and the end of
        # the group stays with the row most recently typed into.
        self.assertEqual(ro.regroup(*line('T', 'P1', 'O1', 'O2', 'P2', 'B'), (), ['P2']), ('P2', 2))

    def test_on_a_tie_the_row_without_the_marker_moves(self):
        # Either move reinstates the groups; the newly created row moving away
        # is precisely what one anticipates observing.
        self.assertEqual(ro.regroup(*line('T', 'O1', 'P1', 'B')), ('O1', 3))
        self.assertEqual(ro.regroup(*line('T', 'O1', 'P1', 'O2', 'B')), ('O1', 3))

    def test_the_empty_top_row_keeps_index_one(self):
        # Moving a row to index 1 while niri's empty top row remains causes
        # niri to insert an additional top row before correcting the active
        # index, and the view jumps.
        self.assertEqual(ro.regroup(*line('T', 'O1', 'O2', 'P1', 'B')), ('P1', 2))

    def test_without_an_empty_top_row_index_one_is_used(self):
        # Without empty-workspace-above-first, no element needs to stay at the
        # top.
        self.assertEqual(ro.regroup(*line('O1', 'O2', 'P1', 'B')), ('P1', 1))

    def test_the_empty_bottom_row_stays_last(self):
        # niri keeps an empty row at the bottom. It is counted among the rows
        # lacking a marker, and as the final one, it never needs to be moved.
        self.assertIsNone(ro.regroup(*line('T', 'P1', 'B')))

    def test_any_order_takes_the_fewest_moves_and_keeps_each_group_in_order(self):
        # The order within every group reflects the history of use and must
        # endure, with each shift altering what the eye follows. A
        # prioritized row that has arrived from another monitor has not yet
        # found its position in that chronology and inserts itself into its
        # group at the top. Every order of up to six rows, with any of its
        # prioritized rows as arrived; the minimal number of moves leaves the
        # longest sequence already matching the target order in place. No
        # move is made to the last position, as behind it niri would add
        # another empty row.
        for n in range(1, 7):
            for marks in itertools.product((False, True), repeat=n):
                tokens = ['T'] + [('P' if m else 'O') + str(i) for i, m in enumerate(marks)] + ['B']
                for joining in subsets([t for t in tokens if t[0] == 'P']):
                    with self.subTest(order=tokens, joining=joining):
                        orders, moves = regrouped(tokens, (), joining)
                        goal = sought(tokens, (), joining)
                        self.assertEqual(orders[-1], goal)
                        self.assertEqual(len(moves), fewest(tokens, goal))
                        self.assertTrue(all(2 <= index <= n + 1 for _, index in moves))


class StateTest(unittest.TestCase):
    def test_a_key_on_an_empty_row_moves_nothing(self):
        # The key is counted according to the row of the window that niri
        # reports as focused, rather than according to niri's focused workspace:
        # on an empty row, no window holds the keyboard, and such a row must not
        # be brought to the front.
        order = order_after()
        order.event({'WorkspaceActivated': {'id': 15, 'focused': True}}, 1.0)
        order.event({'WindowFocusChanged': {'id': None}}, 1.0)
        order.use(2.0)
        self.assertEqual(order.due(2.2), [])

    def test_a_window_opened_with_the_focus_takes_it_over(self):
        # niri does not dispatch a WindowFocusChanged event for a window that is
        # initially focused upon opening.
        order = order_after()
        order.event({'WindowOpenedOrChanged': {'window': win(105, 13, focused=True)}}, 1.0)
        self.assertEqual(order.focus, (105, 13))
        self.assertEqual(order.focus_at, 1.0)

    def test_a_window_moved_to_another_row_moves_the_focus_with_it(self):
        # A column shifted via keybind maintains the window's focus within its
        # new row; that is a change of the row that keys count for.
        order = order_after()
        order.event({'WindowOpenedOrChanged': {'window': win(102, 13, focused=True)}}, 1.0)
        self.assertEqual((order.focus, order.focus_at), ((102, 13), 1.0))

    def test_closing_the_focused_window_leaves_no_focus(self):
        # Until niri reports the next focus, no key counts.
        order = order_after()
        order.event({'WindowClosed': {'id': 102}}, 1.0)
        self.assertIsNone(order.focus)

    def test_a_title_change_of_the_focused_window_is_no_focus_change(self):
        # A terminal retitles its window with each command executed; this
        # must not make the subsequent keys appear as if they followed a
        # switch.
        order = order_after()
        order.event({'WindowOpenedOrChanged': {'window': dict(win(102, 12, focused=True), title='make')}}, 1.0)
        self.assertEqual(order.focus_at, 0.0)

    def test_a_row_activated_on_another_output_without_focus_keeps_the_focus(self):
        # When a window is transferred to the other monitor, a row is
        # activated there, and the focus stays here.
        order = order_after()
        order.event({'WorkspaceActivated': {'id': 23, 'focused': False}}, 1.0)
        self.assertEqual(order.active, {'DP-1': 12, 'HDMI-A-1': 23})
        self.assertEqual(order.active_at['DP-1'], 0.0)
        self.assertTrue(order.workspaces[12]['is_focused'])

    def test_rows_that_cannot_be_read_leave_nothing_to_wait_for(self):
        # A niri-git that has dropped a field from its rows, or changed
        # its type, sends only those rows, beginning with its initial
        # burst (see ReshapedNiri). The check then receives nothing to
        # process, and the daemon must refrain from waking up for it.
        for label, change, error in (('no name', lambda w: w.pop('name'), KeyError),
                                     ('no index', lambda w: w.pop('idx'), KeyError),
                                     ('no output', lambda w: w.pop('output'), KeyError),
                                     ('id as a string', lambda w: w.update(id=str(w['id'])), TypeError),
                                     ('index as a string', lambda w: w.update(idx=str(w['idx'])), TypeError),
                                     ('name as a number', lambda w: w.update(name=w['idx']), TypeError),
                                     ('output as an object', lambda w: w.update(output={'name': w['output']}), TypeError)):
            with self.subTest(label):
                order = ro.RowOrder(log=[].append)
                workspaces, windows = layout(OUTPUTS, ACTIVE, FOCUS)
                for w in workspaces:
                    change(w)
                with self.assertRaises(error):
                    order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 0.0)
                order.event({'WindowsChanged': {'windows': windows}}, 0.0)
                self.assertFalse(order.ready())
                self.assertIsNone(order.timeout(1.0))

    def test_garbled_events_leave_only_readable_rows_to_plan_on(self):
        # A niri-git may drop, rename, or retype any field of any event, at
        # any level of nesting. Each of niri's events, damaged in each of
        # these ways at each location, arrives in the drain before a key's
        # move and is handled as dispatch() handles it. Everything plan()
        # subsequently reads from the rows and windows must still carry
        # niri-ipc's type, and neither the key, nor the check of the groups,
        # nor what the main loop does afterwards may trigger an error: nothing
        # catches it there, so the daemon would end, and a move could name a
        # row that niri does not possess.
        cases = 0
        for label, event in damaged(niri_events()):
            order = order_after(PRIORITIZED, focus=103)
            self.assertEqual(order.due(0.3), [])
            order.use(1.0)
            intents = order.due(1.1)
            self.assertEqual(intents, [('use', (103, 13), 1.0)])
            daemon = ro.Daemon('/nonexistent/niri.sock', log=[].append)
            daemon.order = order
            try:
                daemon.dispatch(('event', event, 1.15))
            except Exception as error:
                self.fail(f'{label}: {type(error).__name__} got past dispatch(): {error}')
            self.assertEqual(unreadable_fields(order), [], label)
            try:
                moves = [order.plan(('settle',))]
                for now in (1.2, 2.5, 2.6):
                    for intent in intents:
                        moves.append(order.plan(intent))
                        if moves[-1] is not None:
                            order.sent(intent, moves[-1], now)
                    order.timeout(now)
                    intents = order.due(now)
            except Exception as error:
                self.fail(f'{label}: {type(error).__name__}: {error}')
            for row, index in filter(None, moves):
                self.assertIn(row, order.workspaces, label)
                self.assertIn(index, range(1, len(order.rows(order.workspaces[row]['output'])) + 1), label)
            cases += 1
        self.assertGreater(cases, 3000)


class GateTest(unittest.TestCase):
    def test_a_key_counts_once_the_focus_has_stayed(self):
        # The plain case: a key, followed by the move after a delay of 0.1 s.
        order = order_after()
        order.use(1.0)
        self.assertEqual(order.due(1.05), [])
        intents = order.due(1.1)
        self.assertEqual(intents, [('use', (102, 12), 1.0)])
        self.assertEqual(order.plan(intents[0]), (12, 2))

    def test_keys_in_a_burst_do_not_put_the_move_off(self):
        # While typing continues, the move is due 0.1 s after the first
        # key, not after the last one.
        order = order_after()
        order.use(1.0)
        order.use(1.05)
        self.assertEqual(order.due(1.1), [('use', (102, 12), 1.0)])

    def test_a_focus_change_handled_after_the_key_cancels_the_move(self):
        # Keys and events arrive via distinct threads and might enter the
        # main loop in a different sequence than their arrival order; the
        # row currently in focus at the time of the move determines the
        # outcome.
        order = order_after()
        order.use(1.0)
        order.event({'WindowFocusChanged': {'id': 103}}, 0.99)
        self.assertIsNone(order.plan(order.due(1.1)[0]))

    def test_a_key_right_after_a_focus_change_does_not_count(self):
        # It could have been entered before the switch and only arrived
        # afterwards.
        order = order_after()
        order.event({'WindowFocusChanged': {'id': 103}}, 1.0)
        order.use(1.05)
        self.assertIsNone(order.pending)
        order.use(1.11)
        self.assertEqual(order.pending, ((103, 13), 1.11))

    def test_a_key_right_after_a_switch_of_the_active_row_does_not_count(self):
        # niri reports the new active row before the new focused window, and a
        # key press in between still finds the old window focused.
        order = order_after()
        order.event({'WorkspaceActivated': {'id': 13, 'focused': True}}, 1.0)
        order.use(1.05)
        self.assertIsNone(order.pending)

    def test_a_switch_of_rows_on_the_other_output_does_not_block_keys(self):
        # The active row on the secondary monitor updates whenever a window
        # moves there, even as typing continues here.
        order = order_after()
        order.event({'WorkspaceActivated': {'id': 23, 'focused': False}}, 1.0)
        order.use(1.05)
        self.assertEqual(order.pending, ((102, 12), 1.05))

    def test_a_focus_change_while_waiting_cancels_the_move(self):
        # The key might have been the final one before a switch, and the row
        # it was typed into is now out of view.
        order = order_after()
        order.use(1.0)
        order.event({'WindowFocusChanged': {'id': 103}}, 1.05)
        self.assertIsNone(order.plan(order.due(1.1)[0]))

    def test_a_focus_that_left_and_came_back_while_waiting_cancels_the_move(self):
        # rofi assumed control of the keyboard and returned it; the key might
        # have been directed toward it.
        order = order_after()
        order.use(1.0)
        order.event({'WindowFocusChanged': {'id': None}}, 1.03)
        order.event({'WindowFocusChanged': {'id': 102}}, 1.06)
        self.assertIsNone(order.plan(order.due(1.1)[0]))

    def test_a_switch_of_the_active_row_while_waiting_cancels_the_move(self):
        # niri delivers information about the active row first; the window focus
        # is updated subsequently.
        order = order_after()
        order.use(1.0)
        order.event({'WorkspaceActivated': {'id': 13, 'focused': True}}, 1.05)
        self.assertIsNone(order.plan(order.due(1.1)[0]))

    def test_without_a_focused_window_no_key_counts(self):
        # niri clears the focus when rofi, the lock screen, or the overview
        # holds the keyboard; a password typed there must not trigger any
        # movement.
        order = order_after()
        order.event({'WindowFocusChanged': {'id': None}}, 0.5)
        order.use(1.0)
        self.assertIsNone(order.pending)

    def test_a_row_already_at_the_front_is_not_moved(self):
        # Each key within a burst is received here; no transmission occurs for
        # the others.
        order = order_after(focus=101)
        order.use(1.0)
        self.assertIsNone(order.plan(order.due(1.1)[0]))

    def test_the_rows_typed_into_last_in_both_groups_are_not_moved(self):
        # build, the last of the prioritized rows, and notes, the first of the
        # others, remain in the positions that keys assigned. Alternating
        # between them using Mod+Page_Up and Mod+Page_Down, along with typing
        # there, results in no movement.
        order = order_after(PRIORITIZED, focus=104)
        order.use(1.0)
        self.assertIsNone(order.plan(order.due(1.1)[0]))
        switch_rows(order, 12, 102, 2.0)
        order.use(2.2)
        self.assertIsNone(order.plan(order.due(2.4)[0]))

    def test_a_used_prioritized_row_goes_to_the_end_of_its_group_and_another_behind_it(self):
        # The two groups: mail and build are granted priority. mail is
        # positioned behind build, at the end of its group, and 13 is placed
        # behind both, at the front of the others.
        order = order_after(PRIORITIZED, focus=101)
        order.use(1.0)
        self.assertEqual(order.plan(order.due(1.1)[0]), (11, 3))
        order = order_after(PRIORITIZED, focus=103)
        order.use(1.0)
        self.assertEqual(order.plan(order.due(1.1)[0]), (13, 4))

    def by_turns(self, *rows):
        """PRIORITIZED after a key in each of rows (mail or build) in turn: the RowOrder and the time niri reported the last move.

        Each key moves a row, and each switch to the next row comes after
        niri's answer to that move and before its report of it, as when
        Mod+Page_Up is pressed right after a key. The next key, 0.101 s
        after the switch, then counts and comes due before the check that
        follows the report.
        """
        windows = {11: 101, 14: 104}
        order = order_after(PRIORITIZED, focus=windows[rows[0]])
        self.assertEqual(order.due(0.3), [])
        typed = 1.0
        order.use(typed)
        for row in rows[1:] + (None,):
            due = typed + ro.STEADY
            intent, = order.due(due)
            move = order.plan(intent)
            self.assertIsNotNone(move)
            order.sent(intent, move, due)
            if row is not None:
                switch_rows(order, row, windows[row], due + 0.005)
            after_move(order, move, due + 0.01)
            if row is None:
                return order, due + 0.01
            typed = due + 0.106
            order.use(typed)

    def test_two_prioritized_rows_typed_into_by_turns_leave_the_last_one_at_the_end(self):
        # A key in mail moves it behind build, and Mod+Page_Up to build
        # occurs before niri has reported that movement, causing a key in
        # build to become due before the check that follows the report: both
        # rows remain in front at that check. build was the last typed and
        # takes the end of the group, and the check leaves it in place.
        order, reported = self.by_turns(11, 14)
        self.assertEqual([w['id'] for w in order.rows('DP-1')], [10, 11, 14, 12, 13, 15])
        self.assertEqual(order.due(reported + ro.SETTLE), [])

    def test_a_prioritized_row_typed_into_again_while_in_front_takes_the_end_again(self):
        # As previously described, and then back to mail and a key located
        # there, once more before the check: mail, already in front,
        # becomes the row typed into last and takes the end of the group,
        # and the check leaves it in place.
        order, reported = self.by_turns(11, 14, 11)
        self.assertEqual([w['id'] for w in order.rows('DP-1')], [10, 14, 11, 12, 13, 15])
        self.assertEqual(order.due(reported + ro.SETTLE), [])

    def test_prioritized_rows_on_one_output_do_not_shift_the_other(self):
        # Each monitor maintains its distinct set of groups.
        order = order_after(PRIORITIZED, {'DP-1': 12, 'HDMI-A-1': 23}, focus=203)
        order.use(1.0)
        self.assertEqual(order.plan(order.due(1.1)[0]), (23, 2))

    def test_nothing_happens_before_the_windows_are_known(self):
        # On a new stream, niri sends the workspaces and instantly follows
        # with the windows, and only the windows tell niri's empty rows from
        # those that hold windows. Both are stamped upon arrival, yet the
        # main loop might reach them late (after waiting for the lock),
        # resulting in the check falling due between the two. notes is
        # positioned above the prioritized build here, and still no moves
        # happen until the windows are recognized; only thereafter does the
        # check run, which moves notes behind build.
        order = ro.RowOrder(log=[].append)
        outputs = reordered(PRIORITIZED, 'DP-1', 10, 11, 12, 14, 13, 15)
        workspaces, windows = layout(outputs, ACTIVE, FOCUS)
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 0.0)
        order.use(1.0)
        self.assertEqual(order.due(1.0), [])
        order.event({'WindowsChanged': {'windows': windows}}, 0.0)
        self.assertEqual(order.plan(order.due(1.0)[0]), (12, 4))

    def test_nothing_moves_while_niri_has_no_monitor(self):
        # niri then keeps every row on no output, within a single list,
        # and discards moves without comment. Within that list, build
        # follows rows lacking the marker, and still nothing is allowed
        # to move. Monitors that niri merely powers off keep their rows.
        order = order_after(PRIORITIZED)
        workspaces = [dict(w, output=None, idx=i) for i, w in enumerate(
            sorted(order.workspaces.values(), key=lambda w: w['id']), 1)]
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 1.0)
        self.assertEqual(order.due(1.2), [])

    def test_a_key_while_niri_has_no_monitor_does_not_count(self):
        # niri then focuses no row, so the key counts for none, and a
        # monitor that comes back a short time afterwards does not change
        # that: the row it shows remains in place.
        order = order_after()
        off = [dict(w, output=None) for w in order.workspaces.values()]
        order.event({'WorkspacesChanged': {'workspaces': off}}, 1.0)
        order.use(2.0)
        on = [dict(w, output=next(o for o, rows in OUTPUTS.items() if any(r[0] == w['id'] for r in rows)))
              for w in off]
        order.event({'WorkspacesChanged': {'workspaces': on}}, 2.05)
        self.assertEqual([i for i in order.due(2.3) if i[0] == 'use'], [])


class SettleTest(unittest.TestCase):
    def test_the_check_of_the_groups_waits_until_the_rows_stay(self):
        # niri issues multiple WorkspacesChanged events in response to a
        # single change, for example two when Mod+N changes only the case of
        # a name: rename-niri-workspace removes the previous name before
        # establishing the new one. The check comes 0.2 s after the final
        # event.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 12, 11, 14, 13, 15))
        self.assertEqual(order.due(0.1), [])
        renamed(order, 0.15, ws12=None)
        self.assertEqual(order.due(0.2), [])
        renamed(order, 0.3, ws12='Notes')
        self.assertEqual(order.due(0.45), [])
        self.assertEqual(order.due(0.5), [('settle',)])

    def test_a_check_due_while_the_rows_change_again_waits_for_them(self):
        # While the daemon is awaiting the lock, niri might signal a change; the
        # move it planned is then made on rows that are still in motion.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 12, 11, 14, 13, 15))
        intents = order.due(0.2)
        renamed(order, 0.25, ws13='later')
        self.assertIsNone(order.plan(intents[0]))


class ReportTest(unittest.TestCase):
    """The wait for niri to report a move of its own before the next move is planned."""

    def build_moved(self, answered=1.4):
        """The check has moved build to 2 for its marker, and niri has answered at answered; a key in 13 is due.

        build gained the marker at 1.0, and right after that its column 104
        moved up into the unnamed row 13, with the focus. The check came due
        at 1.2 while a bind held the lock, and the key typed into 13 at 1.2
        reached the daemon after the lock was free. By 1.3 the focus had
        stayed on 13 for 0.1 s after the key.
        """
        outputs = {'DP-1': [(10, None, []), (11, 'mail', [101]), (13, None, [103]), (14, 'build', [104, 105]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.assertEqual(order.due(0.3), [])
        renamed(order, 1.0, ws14='★ build')
        order.event({'WorkspaceActivated': {'id': 13, 'focused': True}}, 1.05)
        order.event({'WindowOpenedOrChanged': {'window': win(104, 13, focused=True)}}, 1.05)
        self.assertEqual(order.due(1.2), [('settle',)])
        order.use(1.2)
        move = order.plan(('settle',))
        self.assertEqual(move, (14, 2))
        order.sent(('settle',), move, answered)
        return order

    def test_a_key_due_before_niri_reports_a_move_of_its_own_waits_for_the_report(self):
        # niri responds to a move before issuing a report on the rows
        # altered by that move. When planned on the rows excluding the
        # check's move, the key would put 13 in front of build, and the next
        # check would move it behind build once more; when planned on the
        # reported rows, it places 13 directly behind build.
        order = self.build_moved()
        self.assertEqual(order.due(1.41), [])
        after_move(order, (14, 2), 1.42)
        intents = order.due(1.42)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))

    def test_rows_that_niri_reported_before_the_move_do_not_end_the_wait(self):
        # Mod+N on the other monitor just before the move: niri reports the
        # new name before it makes the move, and the daemon reads that
        # report only after niri's answer.
        order = self.build_moved()
        renamed(order, 1.41, ws21='chat')
        self.assertEqual(order.due(1.42), [])
        after_move(order, (14, 2), 1.43)
        self.assertEqual(order.due(1.43), [('use', (104, 13), 1.2)])

    def test_a_row_that_niri_adds_with_the_move_does_not_hide_the_report(self):
        # A window that opens on the bottom empty row as niri makes the
        # move: niri adds another empty row there and issues both updates
        # simultaneously.
        order = self.build_moved()
        workspaces = [dict(w) for w in order.workspaces.values()] + [ws(1001, 6, 'DP-1')]
        for w in workspaces:
            w['idx'] = {10: 1, 14: 2, 11: 3, 13: 4, 15: 5}.get(w['id'], w['idx'])
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 1.42)
        self.assertEqual(order.due(1.42), [('use', (104, 13), 1.2)])

    def test_a_row_that_niri_removes_with_the_move_does_not_hide_the_report(self):
        # The sole column of the unnamed row 12 shifts downward into build,
        # carrying the focus, and niri keeps the emptied row until the
        # switch animation concludes. The check's move of build occurs
        # before this, and niri removes the emptied row along with it.
        outputs = {'DP-1': [(10, None, []), (11, 'mail', [101]), (12, None, [102]), (14, 'build', [104]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        order = order_after(outputs, focus=102)
        self.assertEqual(order.due(0.3), [])
        renamed(order, 1.0, ws14='★ build')
        order.event({'WorkspaceActivated': {'id': 14, 'focused': True}}, 1.05)
        order.event({'WindowOpenedOrChanged': {'window': win(102, 14, focused=True)}}, 1.05)
        self.assertEqual(order.due(1.2), [('settle',)])
        self.assertEqual(order.plan(('settle',)), (14, 2))
        order.sent(('settle',), (14, 2), 1.2)
        workspaces = [dict(w) for w in order.workspaces.values() if w['id'] != 12]
        for w in workspaces:
            w['idx'] = {10: 1, 14: 2, 11: 3, 15: 4}.get(w['id'], w['idx'])
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 1.21)
        order.use(1.25)
        self.assertEqual(order.due(1.35), [('use', (102, 14), 1.25)])

    def test_without_a_report_the_wait_ends_after_a_second(self):
        # Pressing Mod+Shift+Page_Up on 13 as niri executes the move: niri
        # issues a single report on both changes simultaneously, so the rows
        # never settle into the order that the move alone would produce. The
        # daemon remains dormant until the wait period ends, instead of
        # activating repeatedly, and then proceeds to plan using the rows as
        # they currently stand.
        order = self.build_moved()
        workspaces = [dict(w) for w in order.workspaces.values()]
        for w in workspaces:
            w['idx'] = {10: 1, 14: 2, 13: 3, 11: 4, 15: 5}.get(w['id'], w['idx'])
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 1.42)
        self.assertAlmostEqual(order.timeout(1.5), 0.9)
        self.assertEqual(order.due(2.39), [])
        intents = order.due(2.4)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertIsNone(order.plan(intents[0]))
        self.assertEqual(order.due(2.4), [])
        self.assertIsNone(order.timeout(2.5))

    def test_a_check_due_right_after_a_keys_move_waits_for_niri_to_report_it(self):
        # The wait proceeds after a key's move in the same way it does after
        # the check's: build gains the marker at 1.0, and a key in notes at
        # 1.09 is set to occur at the same time as the check at 1.2. The key
        # takes precedence, and with build also leading, it shifts notes
        # ahead of mail, then the check moves build to the top; planned
        # before niri reports the key's move, the check would have operated
        # on the rows without it and made that move again.
        outputs = {'DP-1': [(10, None, []), (11, 'mail', [101]), (12, 'notes', [102]), (14, 'build', [104]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        renamed(order, 1.0, ws14='★ build')
        order.use(1.09)
        intents = order.due(1.2)
        self.assertEqual(intents, [('use', (102, 12), 1.09)])
        move = order.plan(intents[0])
        self.assertEqual(move, (12, 2))
        order.sent(intents[0], move, 1.2)
        self.assertEqual(order.due(1.21), [])
        after_move(order, move, 1.25)
        self.assertEqual(order.due(1.45), [('settle',)])
        self.assertEqual(order.plan(('settle',)), (14, 2))

    def held(self, switch_at):
        """A key in notes at 1.45 while the wait for a report that never comes holds it, and a switch back to 13 at switch_at.

        The key put 13 behind build at 1.1, and Mod+Shift+Page_Up on 13 was
        handled in the same refresh of niri's as that move: niri reports
        both at once, so the rows never show the move alone, and nothing
        comes due for the second that the wait lasts. Mod+Page_Down to
        notes came at 1.3.
        """
        order = order_after(PRIORITIZED, focus=103)
        order.use(1.0)
        intent = order.due(1.1)[0]
        self.assertEqual(order.plan(intent), (13, 4))
        order.sent(intent, (13, 4), 1.1)
        index = {10: 1, 11: 2, 13: 3, 14: 4, 12: 5, 15: 6}
        order.event({'WorkspacesChanged': {'workspaces': [dict(w, idx=index.get(w['id'], w['idx']))
                                                          for w in order.workspaces.values()]}}, 1.15)
        order.event({'WorkspaceActivated': {'id': 12, 'focused': True}}, 1.3)
        order.event({'WindowFocusChanged': {'id': 102}}, 1.3)
        order.use(1.45)
        order.event({'WorkspaceActivated': {'id': 13, 'focused': True}}, switch_at)
        order.event({'WindowFocusChanged': {'id': 103}}, switch_at)
        self.assertEqual(order.due(2.0), [])
        intents = order.due(2.11)
        self.assertEqual(intents, [('use', (102, 12), 1.45)])
        return order, intents[0]

    def test_a_key_that_the_wait_holds_counts_as_it_would_without_the_wait(self):
        # The focus stayed on notes 0.15 s before the key and 0.2 s after
        # it, meaning the key satisfies the 0.1 s rule, even though 13
        # regains the focus by the time the wait concludes: 13 moves behind
        # notes. A switch occurring after the wait, while the lock is still
        # being waited for, cancels the key, just as it does any key.
        order, intent = self.held(switch_at=1.65)
        self.assertEqual(order.plan(intent), (13, 5))
        order.event({'WindowFocusChanged': {'id': 101}}, 2.2)
        self.assertIsNone(order.plan(intent))

    def test_a_switch_right_after_a_key_that_the_wait_holds_still_cancels_it(self):
        # A switch occurring 0.05 s after the key: according to the
        # 0.1 s rule, the key does not count, and the wait must not change
        # that.
        order, intent = self.held(switch_at=1.5)
        self.assertIsNone(order.plan(intent))

    def test_a_key_that_nothing_holds_moves_its_row_once_its_focus_has_stayed(self):
        # The reference for the keys below that the wait holds: if the bind
        # had released the lock early enough for niri to report the check's
        # move prior to 1.3, the key would have come due at that moment,
        # ahead of any of the switches below, and would have moved 13 behind
        # build.
        order = self.build_moved(answered=1.25)
        after_move(order, (14, 2), 1.27)
        intents = order.due(1.3)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))

    def test_a_switch_before_niris_report_does_not_cancel_a_key_that_the_wait_holds(self):
        # Mod+Page_Up to mail arrives at the daemon at 1.41, even as it
        # awaits niri's report on the check's move, after the focus had
        # remained on 13 for 0.1 s: the key still moves 13 regardless.
        order = self.build_moved()
        switch_rows(order, 11, 101, 1.41)
        after_move(order, (14, 2), 1.42)
        intents = order.due(1.42)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))

    def test_a_switch_right_after_a_key_still_cancels_it_when_niris_report_ends_the_wait(self):
        # Mod+Page_Up to mail arrives at 1.25, 0.05 s after the key:
        # according to the 0.1 s rule the key does not count, and niri's
        # report at 1.42 must not change that. The report goes through
        # hold() before it ends the wait (see event()), and only hold()'s
        # check that the key still counts keeps the report from excusing
        # the key.
        order = self.build_moved()
        switch_rows(order, 11, 101, 1.25)
        after_move(order, (14, 2), 1.42)
        intents = order.due(1.42)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertIsNone(order.plan(intents[0]))

    def test_a_switch_within_niris_report_does_not_cancel_a_key_that_the_wait_holds(self):
        # Mod+Page_Up processed within the same refresh cycle of niri as the
        # check's move: the WorkspacesChanged event that shows the move also
        # shows mail as the active row, and no further events arrived after
        # the key's 0.1 s interval ended. The key is evaluated based on the
        # focus from before that report.
        order = self.build_moved()
        after_move(order, (14, 2), 1.42, switched=11)
        order.event({'WindowFocusChanged': {'id': 101}}, 1.42)
        intents = order.due(1.42)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))

    def test_an_event_before_niris_report_does_not_decide_whether_a_held_key_counts(self):
        # A window in mail changes its title at 1.41, occurring between the
        # end of the key's 0.1 s and the report that shows the move and the
        # switch: the key counts, just as it does when no arrival precedes
        # the report.
        order = self.build_moved()
        order.event({'WindowOpenedOrChanged': {'window': dict(win(101, 11), title='make')}}, 1.41)
        after_move(order, (14, 2), 1.42, switched=11)
        order.event({'WindowFocusChanged': {'id': 101}}, 1.42)
        intents = order.due(1.42)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))

    def test_a_switch_right_after_niris_report_does_not_cancel_a_key_that_the_wait_holds(self):
        # Mod+Page_Up during the refresh immediately following the check's
        # move: niri's report on the move and the switch both arrive at the
        # daemon prior to the main loop processing the report, the key comes
        # due at 1.43, and the drain preceding its move handles the switch.
        # Only what arrives after the key came due is counted against it,
        # such as a switch to build at 1.44.
        order = self.build_moved()
        after_move(order, (14, 2), 1.42)
        intents = order.due(1.43)
        self.assertEqual(intents, [('use', (104, 13), 1.2)])
        self.assertEqual(order.plan(intents[0]), (13, 3))
        switch_rows(order, 11, 101, 1.425)
        self.assertEqual(order.plan(intents[0]), (13, 3))
        switch_rows(order, 14, 105, 1.44)
        self.assertIsNone(order.plan(intents[0]))

    def test_a_key_and_a_check_due_together_come_one_after_the_other(self):
        # Each move is planned on the rows as the prior one left them, and a
        # key takes precedence. Here, the key in build, already the last of
        # the prioritized rows, triggers no shift, and the check that was due
        # with it still comes.
        order = order_after(PRIORITIZED, focus=104)
        self.assertEqual(order.due(0.3), [])
        renamed(order, 1.0, ws23='★ chat')
        order.use(1.15)
        intents = order.due(1.5)
        self.assertEqual(intents, [('use', (104, 14), 1.15)])
        self.assertIsNone(order.plan(intents[0]))
        intents = order.due(1.5)
        self.assertEqual(intents, [('settle',)])
        self.assertEqual(order.plan(intents[0]), (23, 2))


class MarkerTest(unittest.TestCase):
    def checked(self, order, at):
        """Runs the check of the groups that comes due at at, and returns its move."""
        intents = order.due(at)
        return order.plan(intents[0]) if intents else None

    def test_a_row_that_gains_the_marker_right_behind_the_prioritized_rows_stays(self):
        # Giving priority to a row constitutes its use, which puts it at the
        # end of the prioritized rows. The row given priority is usually the
        # one currently in use, the first among the others, and thus
        # situated just behind them: notes becomes the last prioritized row
        # in its current position.
        order = order_after(PRIORITIZED)
        self.assertIsNone(self.checked(order, 0.3))
        renamed(order, 1.0, ws12='★ notes')
        self.assertIsNone(self.checked(order, 1.2))

    def test_a_row_that_gains_the_marker_in_front_of_the_prioritized_rows_goes_behind_them(self):
        # notes stands ahead of mail and build, where the check meant to
        # position it behind them gave up, as a bind held the lock. Once
        # notes is prioritized, the check alone would leave it there, at the
        # front of its new group; the gain is its use and puts it at the end.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 12, 11, 14, 13, 15))
        self.assertEqual(self.checked(order, 0.3), (12, 4))
        renamed(order, 1.0, ws12='★ notes')
        self.assertEqual(self.checked(order, 1.2), (12, 4))

    def test_a_row_that_loses_the_marker_moves_behind_the_prioritized_rows(self):
        # It joins the others at their front.
        order = order_after(PRIORITIZED)
        self.checked(order, 0.3)
        renamed(order, 1.0, ws11='mail')
        self.assertEqual(self.checked(order, 1.2), (11, 3))

    def among(self):
        """mail, notes and build prioritized in that order, then 13; the check after the start has run."""
        order = order_after(reordered(marked(OUTPUTS, 11, 12, 14), 'DP-1', 10, 11, 12, 14, 13, 15))
        self.assertIsNone(self.checked(order, 0.3))
        return order

    def test_the_rows_behind_a_row_that_loses_the_marker_keep_their_place(self):
        # notes, situated between mail and build, loses the marker and
        # goes behind build, positioning itself at the front of the
        # others. build now resides beneath a row lacking the marker, yet
        # it has not come from elsewhere: it stays at the end of its
        # group.
        order = self.among()
        renamed(order, 1.0, ws12='notes')
        self.assertEqual(self.checked(order, 1.2), (12, 4))

    def test_a_key_right_after_a_row_loses_the_marker_keeps_the_rows_behind_it_in_place(self):
        # As previously stated, and as typing continues within notes
        # immediately following the toggle, a key located there becomes due
        # before the check: it plans as the check would and moves notes
        # behind build.
        order = self.among()
        renamed(order, 1.0, ws12='notes')
        order.use(1.05)
        intents = order.due(1.05 + ro.STEADY)
        self.assertEqual(intents, [('use', (102, 12), 1.05)])
        self.assertEqual(order.plan(intents[0]), (12, 4))

    def test_the_first_check_moves_no_row_for_its_marker(self):
        # Nothing has been altered so far; the rows that niri presents
        # upon the daemon's initiation remain exactly as they were
        # previously left.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 14, 11, 12, 13, 15))
        self.assertIsNone(self.checked(order, 0.3))

    def test_a_gain_at_the_end_already_is_no_reason_to_move_later(self):
        # A row that has acquired the marker in its proper location, at
        # the end of the prioritized rows, has arrived. Once a different
        # row gains the marker and goes behind it, becoming the most
        # recent, the first one must stay in place.
        order = order_after(OUTPUTS, focus=101)
        self.checked(order, 0.3)
        renamed(order, 1.0, ws11='★ mail')
        self.assertIsNone(self.checked(order, 1.2))
        renamed(order, 2.0, ws14='★ build')
        self.assertEqual(self.checked(order, 2.2), (14, 3))
        workspaces = [dict(w) for w in order.workspaces.values()]
        for w in workspaces:
            w['idx'] = {11: 2, 14: 3, 12: 4, 13: 5}.get(w['id'], w['idx'])
        order.sent(('settle',), (14, 3), 2.2)
        order.event({'WorkspacesChanged': {'workspaces': workspaces}}, 2.5)
        self.assertIsNone(self.checked(order, 2.7))

    def test_a_row_that_gains_the_marker_while_another_leads_comes_after_it(self):
        # A key in mail moves it behind build, and immediately afterwards
        # notes, now in view, receives the marker, before the check that
        # follows the move: mail remains in front at that check. The gain
        # is the later use, so notes, positioned right behind mail, stays
        # at the end of the group.
        order = order_after(PRIORITIZED, focus=101)
        self.assertIsNone(self.checked(order, 0.3))
        order.use(1.0)
        intent = order.due(1.1)[0]
        self.assertEqual(order.plan(intent), (11, 3))
        order.sent(intent, (11, 3), 1.1)
        after_move(order, (11, 3), 1.11)
        switch_rows(order, 12, 102, 1.12)
        renamed(order, 1.2, ws12='★ notes')
        self.assertIsNone(self.checked(order, 1.4))

    def test_a_row_in_front_that_gains_the_marker_comes_after_the_rows_typed_into_since(self):
        # A key in notes moves it to the front among the others, and a key
        # in mail becomes due prior to the check that comes next (see
        # GateTest.by_turns), so that both rows are in front. Then notes,
        # back in view, receives the marker: even though it was noted in
        # front before mail, it was used last, and thus remains right
        # behind mail, staying at the end of the group.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 11, 14, 13, 12, 15))
        self.assertIsNone(self.checked(order, 0.3))
        order.use(1.0)
        intent = order.due(1.1)[0]
        self.assertEqual(order.plan(intent), (12, 4))
        order.sent(intent, (12, 4), 1.1)
        switch_rows(order, 11, 101, 1.105)
        after_move(order, (12, 4), 1.11)
        order.use(1.206)
        intent = order.due(1.206 + ro.STEADY)[0]
        self.assertEqual(order.plan(intent), (11, 3))
        order.sent(intent, (11, 3), 1.306)
        after_move(order, (11, 3), 1.316)
        switch_rows(order, 12, 102, 1.32)
        renamed(order, 1.4, ws12='★ notes')
        self.assertIsNone(self.checked(order, 1.6))

    def test_a_row_moved_by_hand_after_its_use_stays_where_it_was_put(self):
        # After a key has put its row at the front, the sequence in which
        # the rows appear conveys the same information, and the row no
        # longer leads its group automatically. Mod+Shift+Page_Down then
        # swaps it with the row beneath, and the check leaves the rows as
        # they are.
        order = order_after(PRIORITIZED, focus=103)
        order.use(1.0)
        intent = order.due(1.1)[0]
        move = order.plan(intent)
        self.assertEqual(move, (13, 4))
        order.sent(intent, move, 1.1)
        after_move(order, move, 1.15)
        self.assertIsNone(self.checked(order, 1.35))
        after_move(order, (13, 5), 2.0)
        self.assertIsNone(self.checked(order, 2.2))

    def test_a_key_after_a_gain_that_has_not_moved_yet_comes_last(self):
        # notes gains the marker ahead of mail and build (as in
        # test_a_row_that_gains_the_marker_in_front_of_the_prioritized_rows_goes_behind_them),
        # yet the action to position it at their rear does not take place,
        # since the lock stayed held. Subsequently, mail is typed into: the key
        # is the latest, therefore mail goes to the extreme end and notes
        # directly in front of it, which in this case involves a single move --
        # the relocation of build to the front.
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 12, 11, 14, 13, 15), focus=101)
        self.checked(order, 0.3)
        renamed(order, 1.0, ws12='★ notes')
        self.assertEqual(self.checked(order, 1.2), (12, 4))
        order.use(2.0)
        self.assertEqual(order.plan(order.due(2.1)[0]), (14, 2))

    def test_a_key_before_the_check_of_a_gain_puts_the_row_where_the_check_will(self):
        # build gets the marker via a command typed into notes (niri msg
        # action set-workspace-name), and the Return that runs it is a key
        # in notes that comes due before the check. The gain is the use of
        # build: the key puts it at the end of the prioritized rows, just
        # above notes, exactly as the check does, so the check has nothing
        # left to move.
        order = order_after(marked(OUTPUTS, 11))
        self.assertIsNone(self.checked(order, 0.3))
        order.use(1.0)
        renamed(order, 1.01, ws14='★ build')
        intents = order.due(1.1)
        self.assertEqual(intents, [('use', (102, 12), 1.0)])
        move = order.plan(intents[0])
        self.assertEqual(move, (14, 3))
        order.sent(intents[0], move, 1.1)
        after_move(order, move, 1.11)
        self.assertIsNone(self.checked(order, 1.31))

    def test_a_key_in_a_prioritized_row_before_the_check_of_another_rows_gain_moves_nothing(self):
        # As above, but the command is typed into build, the final one among
        # the prioritized rows, and gives the marker to notes, positioned
        # directly behind it. The gain is the later use, and the check puts
        # it after the rows that were typed into prior to it; the key counts
        # it there as well and finds nothing to shift. Previously, the key
        # moved build behind notes, and the check restored it to its prior
        # position.
        order = order_after(PRIORITIZED, focus=104)
        self.assertIsNone(self.checked(order, 0.3))
        order.use(1.0)
        renamed(order, 1.01, ws12='★ notes')
        intents = order.due(1.1)
        self.assertEqual(intents, [('use', (104, 14), 1.0)])
        self.assertIsNone(order.plan(intents[0]))
        self.assertIsNone(self.checked(order, 1.25))
        self.assertEqual(order.front, {})

    def test_a_key_in_a_row_that_gains_the_marker_along_with_another_plans_both_as_the_check_will(self):
        # A command typed into notes gives the marker to notes and to 13,
        # and a key located there becomes due before the check. The check
        # notes both gains in niri's order of the rows, notes followed by
        # 13, and the key plans them in identical order, so neither moves
        # a row.
        order = order_after(PRIORITIZED)
        self.assertIsNone(self.checked(order, 0.3))
        order.use(1.0)
        renamed(order, 1.01, ws12='★ notes', ws13='★ todo')
        intents = order.due(1.1)
        self.assertEqual(intents, [('use', (102, 12), 1.0)])
        self.assertIsNone(order.plan(intents[0]))
        self.assertIsNone(self.checked(order, 1.25))
        self.assertEqual(order.front, {})

    def test_a_gain_counts_after_a_key_in_another_prioritized_row_that_comes_due_before_its_check(self):
        # notes gets the marker from a command that a delay runs (sleep 2 &&
        # niri msg action set-workspace-name), while typing continues in
        # build, and a key there 0.05 s after the gain becomes due before
        # the check. The check puts the gain after the rows typed into
        # before it, so the key plans it there as well: neither moves a row,
        # and notes remains the last of the prioritized rows until the next
        # key in build.
        order = order_after(PRIORITIZED, focus=104)
        self.assertIsNone(self.checked(order, 0.3))
        renamed(order, 0.95, ws12='★ notes')
        order.use(1.0)
        intents = order.due(1.1)
        self.assertEqual(intents, [('use', (104, 14), 1.0)])
        self.assertIsNone(order.plan(intents[0]))
        self.assertIsNone(self.checked(order, 1.2))
        self.assertEqual(order.front, {})
        order.use(1.3)
        self.assertEqual(order.plan(order.due(1.3 + ro.STEADY)[0]), (14, 4))

    def test_a_second_key_before_the_check_finds_its_row_first_already(self):
        # As typing persists, the subsequent key frequently arrives before
        # the check that comes after the move of the first one, so the row
        # is still noted as leading. That key finds the row already first
        # and performs no movement.
        order = order_after(PRIORITIZED, focus=103)
        order.use(1.0)
        intent = order.due(1.1)[0]
        move = order.plan(intent)
        order.sent(intent, move, 1.1)
        after_move(order, move, 1.15)
        order.use(1.2)
        self.assertIsNone(order.plan(order.due(1.3)[0]))


class JoinTest(unittest.TestCase):
    """Prioritized rows that come from another monitor without the focus and join their group without being typed into: at its top, among the rows used longest ago; and the row that comes with the focus, which counts as used."""

    def test_a_prioritized_row_from_a_monitor_that_goes_away_joins_at_the_top(self):
        # build and notes were the most recently typed into and are
        # positioned side by side. HDMI-A-1 departs, and niri appends its
        # rows that hold windows or bear a name, chat among them,
        # immediately preceding the last row of DP-1, behind notes. chat
        # goes to the top of the prioritized rows, among those used the
        # longest ago; build keeps the end of the group, and one Mod+Page_Up
        # from notes still reaches it.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        self.assertEqual(row_ids(order), [10, 11, 14, 12, 13, 21, 23, 15])
        self.assertEqual(settled(order, 1.2), [(21, 2)])
        self.assertEqual(row_ids(order), [10, 21, 11, 14, 12, 13, 23, 15])

    def test_two_prioritized_rows_from_a_monitor_that_goes_away_keep_their_order_at_the_top(self):
        # HDMI-A-1 departs, and chat and news arrive behind notes; the
        # minimal number of moves takes notes and then mail down behind
        # them. niri reports the arrival once, before the first move, and
        # it stays noted until the rows are in order, so the second move
        # still comes.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101]), (12, 'notes', [102]), (15, None, [])],
                   'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]), (22, None, [])]}
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        self.assertEqual(settled(order, 1.2), [(12, 5), (11, 4)])
        self.assertEqual(row_ids(order), [10, 21, 23, 11, 12, 15])
        self.assertEqual(order.arrived, {})

    def test_two_prioritized_rows_that_arrive_below_the_others_move_up_one_at_a_time_in_their_order(self):
        # HDMI-A-1 departs, and chat and news arrive behind the four rows
        # of DP-1, which remain unchanged: chat moves to the top, followed
        # immediately by news. After the first move both are still noted
        # as arrived, so news neither passes chat nor ends up behind mail.
        outputs = dict(marked(OUTPUTS, 11), **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]),
                                                          (23, '★ news', [203]), (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        self.assertEqual(row_ids(order), [10, 11, 12, 13, 14, 21, 23, 15])
        self.assertEqual(settled(order, 1.2), [(21, 2), (23, 3)])
        self.assertEqual(row_ids(order), [10, 21, 23, 11, 12, 13, 14, 15])
        self.assertEqual(order.arrived, {})

    def test_a_monitor_that_goes_away_right_after_the_start_brings_rows_that_join_at_the_top(self):
        # HDMI-A-1 departs 0.1 s after the daemon has started, before its
        # first check. The rows niri reported at startup were found in
        # place, not relocated, so mail and build keep the order of their
        # group, and only chat joins them at the top.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        unplugged(order, 'HDMI-A-1', 0.1)
        self.assertEqual(settled(order, 0.4), [(21, 2)])
        self.assertEqual(row_ids(order), [10, 21, 11, 14, 12, 13, 23, 15])

    def test_a_prioritized_row_moved_over_from_another_monitor_joins_at_the_top(self):
        # niri msg action move-workspace-to-monitor --reference places chat,
        # a row lacking focus, immediately beneath build, the active row on
        # DP-1, at the end of the prioritized rows, where the row most
        # recently typed into belongs. chat is instead positioned at the
        # top of that group.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 23}, focus=104)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 21, 'DP-1', 1.0)
        self.assertEqual(row_ids(order), [10, 11, 14, 21, 12, 13, 15])
        self.assertEqual(settled(order, 1.2), [(21, 2)])
        self.assertEqual(row_ids(order), [10, 21, 11, 14, 12, 13, 15])

    def test_a_prioritized_row_moved_over_with_the_focus_stays_at_the_end_of_its_group(self):
        # niri msg action move-workspace-to-monitor without --reference takes
        # build, the focused row, to HDMI-A-1, directly beneath chat, the
        # active row located there, and build keeps the focus. It is the row
        # currently under work and counts as used immediately: it stays at
        # the end of the prioritized rows, in the position it entered, rather
        # than moving to their top, from which the next key in it would
        # return it instantly.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 14, 'HDMI-A-1', 1.0)
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 14, 23, 22])
        self.assertTrue(order.workspaces[14]['is_focused'])
        self.assertEqual(settled(order, 1.2), [])
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 14, 23, 22])

    def test_a_key_in_a_row_moved_over_with_the_focus_before_the_check_moves_nothing(self):
        # As above, and a key typed into build 0.12 s after the move remains
        # in waiting status for its 0.1 s when the check comes due. The
        # check finds build at the end of the prioritized rows already, where
        # its use puts it, and so does the key: neither causes it to shift.
        # Taken as a row that joins at the top, build was placed there at the
        # check, and the key moved it straight back.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 14, 'HDMI-A-1', 1.0)
        order.use(1.12)
        self.assertEqual(settled(order, 1.2), [])
        intents = order.due(1.12 + ro.STEADY)
        self.assertEqual(intents, [('use', (104, 14), 1.12)])
        self.assertIsNone(order.plan(intents[0]))
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 14, 23, 22])

    def test_a_prioritized_row_moved_over_with_the_focus_in_front_of_another_goes_to_the_end_of_its_group(self):
        # niri places build directly beneath chat, the active row of
        # HDMI-A-1, and thus in front of news, the prioritized row most
        # recently used there. As the row currently being worked on, build
        # is positioned behind news, at the end of the prioritized rows,
        # rather than at their top; a key within it then causes no change.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 14, 'HDMI-A-1', 1.0)
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 14, 23, 22])
        self.assertEqual(settled(order, 1.2), [(14, 4)])
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 23, 14, 22])
        order.use(2.0)
        self.assertIsNone(order.plan(order.due(2.0 + ro.STEADY)[0]))

    def test_a_row_without_the_marker_moved_over_with_the_focus_goes_to_the_front_of_its_group(self):
        # The same applies to a row lacking the marker: notes, the focused row,
        # gets relocated to HDMI-A-1 with the focus and appears immediately
        # below the active row there, further down within the rows without the
        # marker. It is the row currently under work, thus it counts as used
        # instantly and goes to the front of its group, just behind chat, as a
        # key in it would place it.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (24, None, [204]), (22, None, [])]})
        order = order_after(outputs, {'DP-1': 12, 'HDMI-A-1': 24}, focus=102)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 12, 'HDMI-A-1', 1.0)
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 23, 24, 12, 22])
        self.assertTrue(order.workspaces[12]['is_focused'])
        self.assertEqual(settled(order, 1.2), [(12, 3)])
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 12, 23, 24, 22])
        order.use(2.0)
        self.assertIsNone(order.plan(order.due(2.0 + ro.STEADY)[0]))

    def test_a_row_moved_over_with_the_focus_comes_after_the_rows_typed_into_before(self):
        # A key in mail moves it behind build, and a key press in chat on
        # HDMI-A-1 becomes due prior to the check that follows (see
        # GateTest.by_turns), ensuring both rows are in front. Then mail,
        # returned to view, is moved over to HDMI-A-1 with the focus,
        # directly beneath chat: despite having been noted in front before
        # chat, it is the row most recently used, so it stays behind chat,
        # at the end of the group.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, focus=101)
        self.assertEqual(order.due(0.3), [])
        order.use(1.0)
        intent = order.due(1.1)[0]
        self.assertEqual(order.plan(intent), (11, 3))
        order.sent(intent, (11, 3), 1.1)
        switch_rows(order, 21, 201, 1.105)
        after_move(order, (11, 3), 1.11)
        order.use(1.206)
        intent = order.due(1.206 + ro.STEADY)[0]
        self.assertEqual(order.plan(intent), (21, 3))
        order.sent(intent, (21, 3), 1.306)
        after_move(order, (21, 3), 1.316)
        switch_rows(order, 11, 101, 1.32)
        moved_to(order, 11, 'HDMI-A-1', 1.4)
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 23, 21, 11, 22])
        self.assertEqual(settled(order, 1.6), [])
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 23, 21, 11, 22])

    def test_the_rows_of_the_focused_monitor_that_goes_away_join_at_the_top(self):
        # DP-1 departs while mail retains the focus at that location. niri
        # directs the focus to the active row of HDMI-A-1, the monitor
        # remaining, so mail does not come with the focus: it joins the
        # prioritized rows there at the top, alongside build, just as every
        # row from a monitor that moves away does. If mail had been taken
        # for a row moved over with the focus, it would have gone to their
        # end.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 11, 'HDMI-A-1': 21}, focus=101)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'DP-1', 1.0)
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 21, 23, 11, 14, 12, 13, 22])
        self.assertTrue(order.workspaces[21]['is_focused'])
        self.assertEqual(settled(order, 1.2), [(23, 5), (21, 4)])
        self.assertEqual(row_ids(order, 'HDMI-A-1'), [20, 11, 14, 21, 23, 12, 13, 22])

    def test_a_prioritized_row_that_arrives_after_the_first_move_joins_as_well(self):
        # chat arrives as previously described and moves to the top, and
        # before the check that comes after this movement, HDMI-A-1
        # departs and news arrives behind the others. The rows are not
        # yet in order, so chat remains noted, and news is noted
        # alongside it: it comes immediately behind chat, neither above
        # it nor situated between build and notes.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]),
                                                    (22, None, [])]})
        order = order_after(outputs, {'DP-1': 14, 'HDMI-A-1': 23}, focus=104)
        self.assertEqual(order.due(0.3), [])
        moved_to(order, 21, 'DP-1', 1.0)
        intent, = order.due(1.2)
        self.assertEqual(order.plan(intent), (21, 2))
        order.sent(intent, (21, 2), 1.2)
        after_move(order, (21, 2), 1.21)
        unplugged(order, 'HDMI-A-1', 1.3)
        self.assertEqual(row_ids(order), [10, 21, 11, 14, 12, 13, 23, 15])
        self.assertEqual(settled(order, 1.5), [(23, 3)])
        self.assertEqual(row_ids(order), [10, 21, 23, 11, 14, 12, 13, 15])
        self.assertEqual(order.arrived, {})

    def test_a_key_before_the_check_puts_a_prioritized_row_that_arrived_at_the_top(self):
        # Typing continues in notes while HDMI-A-1 departs, causing a key
        # there to become due before the check. niri's report of the rows
        # has already noted chat as arrived, and the key puts it at the
        # top of the prioritized rows, just as the check does, rather than
        # between build and notes, from where the check would have shifted
        # it.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101]), (14, '★ build', [104]), (12, 'notes', [102]),
                            (15, None, [])],
                   'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]), (22, None, [])]}
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        order.use(1.05)
        intents = order.due(1.05 + ro.STEADY)
        self.assertEqual(intents, [('use', (102, 12), 1.05)])
        self.assertEqual(order.plan(intents[0]), (21, 2))

    def test_a_row_that_arrives_and_gets_the_marker_before_the_check_goes_to_the_end_of_the_group(self):
        # HDMI-A-1 departs, and chat, still lacking the marker, comes in
        # behind the others; immediately thereafter, a command typed into
        # notes gives it the marker, and the Return that runs it becomes
        # due before the check. The gain is the use of chat and puts it at
        # the end of the prioritized rows, by the key as well as by the
        # check, not at their top.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, 'chat', [201]), (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        order.use(1.05)
        renamed(order, 1.06, ws21='★ chat')
        intents = order.due(1.05 + ro.STEADY)
        self.assertEqual(intents, [('use', (102, 12), 1.05)])
        move = order.plan(intents[0])
        self.assertEqual(move, (21, 4))
        order.sent(intents[0], move, 1.15)
        after_move(order, move, 1.16)
        self.assertEqual(settled(order, 1.4), [])
        self.assertEqual(row_ids(order), [10, 11, 14, 21, 12, 13, 15])
        self.assertEqual(order.arrived, {})

    def test_a_prioritized_row_that_comes_back_on_another_monitor_after_both_went_joins_at_the_top(self):
        # Both monitors go away in a single refresh, and niri keeps every
        # row on no output, with HDMI-A-1’s rows positioned behind those
        # of DP-1. Only DP-1 reappears, carrying all of them: chat was
        # previously on HDMI-A-1, so it joins the prioritized rows at the
        # top, whereas mail and build were on DP-1 and keep their original
        # order.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        monitors_gone(order, 'HDMI-A-1', 1.0)
        self.assertEqual(order.due(1.5), [])
        monitor_back(order, 'DP-1', 12, 2.0)
        top, *_, bottom = row_ids(order)
        self.assertEqual(row_ids(order), [top, 11, 14, 12, 13, 21, 23, bottom])
        self.assertEqual(settled(order, 2.2), [(21, 2)])
        self.assertEqual(row_ids(order), [top, 21, 11, 14, 12, 13, 23, bottom])

    def test_a_prioritized_row_that_arrived_before_the_monitors_went_off_joins_at_the_top_when_one_comes_back(self):
        # The monitors go off one at a time, as when a switch cuts their power,
        # and niri reports each in sequence: first HDMI-A-1, whose rows come
        # to DP-1 as when it goes away, then DP-1, which leaves every row
        # without an output. Only DP-1 returns, where niri last reported
        # chat, so chat does not arrive there anew. It still joins the
        # prioritized rows at the top regardless: the arrival noted when
        # HDMI-A-1 went stays noted while niri has no monitor, through the
        # check that comes due then and finds no row on DP-1 to put in
        # order.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        last_monitor_gone(order, 1.05)
        self.assertEqual(order.due(1.5), [])
        monitor_back(order, 'DP-1', 12, 3.0)
        top, *_, bottom = row_ids(order)
        self.assertEqual(row_ids(order), [top, 11, 14, 12, 13, 21, 23, bottom])
        self.assertEqual(settled(order, 3.2), [(21, 2)])
        self.assertEqual(row_ids(order), [top, 21, 11, 14, 12, 13, 23, bottom])

    def test_the_rows_are_back_where_they_were_when_the_monitors_go_off_and_on_one_at_a_time(self):
        # The monitors go off and come back on sequentially, in identical
        # sequence, as with a switch for their power, with niri reporting
        # each phase individually. HDMI-A-1 powers down first, and its rows
        # come to DP-1; subsequently, DP-1 powers down. HDMI-A-1 powers back
        # up first and acquires all rows, and niri directs focus to chat, the
        # row that was active on it; then DP-1 powers back up and takes its
        # respective rows. No row holds focus while niri has no monitor, so
        # chat did not come with the focus: every row resumes its prior
        # position, and nothing shifts. If chat had been taken for a row
        # moved over with focus, it would have ended up behind news.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        last_monitor_gone(order, 1.05)
        self.assertEqual(order.due(1.5), [])
        monitor_back(order, 'HDMI-A-1', 21, 3.0)
        self.assertTrue(order.workspaces[21]['is_focused'])
        monitor_beside(order, 'DP-1', [11, 14, 12, 13], 12, 3.05)
        self.assertEqual(settled(order, 3.25), [])
        self.assertEqual(row_ids(order)[1:-1], [11, 14, 12, 13])
        self.assertEqual(row_ids(order, 'HDMI-A-1')[1:-1], [21, 23])
        self.assertEqual(order.arrived, {})

    def test_a_row_that_comes_over_between_two_event_streams_keeps_the_order_of_its_group(self):
        # niri ends the stream of a reader that falls behind (see
        # FakeNiri.drop_streams), and what it reported last might never
        # arrive at the daemon: here that HDMI-A-1 was removed. Following
        # such a gap, the daemon cannot tell how the rows ended up where the
        # next stream shows them: chat might have arrived alongside the
        # focus, or been moved by hand afterwards. Thus, a new stream starts
        # as the daemon does, keeping nothing from the old one, not even the
        # outputs where the rows were observed, and the rows niri reports
        # are taken as found: chat, positioned beneath the others, maintains
        # its group's order and is placed at the end of the prioritized
        # rows.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        niri = order_after(outputs)
        unplugged(niri, 'HDMI-A-1', 1.0)
        reconnected(order, 1.1, niri)
        self.assertEqual(row_ids(order), [10, 11, 14, 12, 13, 21, 23, 15])
        self.assertEqual(settled(order, 1.3), [(21, 4)])
        self.assertEqual(row_ids(order), [10, 11, 14, 21, 12, 13, 23, 15])

    def test_an_arrival_noted_before_the_event_stream_ends_goes_with_it(self):
        # HDMI-A-1 departs, and niri ends the stream immediately following
        # its report, before the check. The arrival noted from that report
        # is forgotten along with everything the daemon kept from the old
        # stream, for the identical reason stated above: the reports lost
        # with it might have moved chat since. chat goes to the end of the
        # prioritized rows.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        order = order_after(outputs)
        self.assertEqual(order.due(0.3), [])
        unplugged(order, 'HDMI-A-1', 1.0)
        reconnected(order, 1.05)
        self.assertEqual(settled(order, 1.25), [(21, 4)])
        self.assertEqual(row_ids(order), [10, 11, 14, 21, 12, 13, 23, 15])


class BoundaryTest(unittest.TestCase):
    """Prioritized rows below rows without the marker for another reason than coming from another monitor: put back, each group in its order."""

    def test_mod_shift_page_up_from_the_first_other_row_into_the_prioritized_rows_is_undone(self):
        # notes is the row without the marker typed into last, positioned
        # immediately behind build, and Mod+Shift+Page_Up swaps the two.
        # Each group keeps its order, so notes returns to its place behind
        # build, which stays at the end of the prioritized rows, the
        # location where the row last typed into belongs.
        order = order_after(PRIORITIZED)
        self.assertEqual(order.due(0.3), [])
        swapped(order, True, 1.0)
        self.assertEqual(row_ids(order), [10, 11, 12, 14, 13, 15])
        self.assertEqual(settled(order, 1.2), [(12, 4)])
        self.assertEqual(row_ids(order), [10, 11, 14, 12, 13, 15])

    def test_mod_shift_page_down_from_the_last_prioritized_row_into_the_others_is_undone(self):
        # The identical swap from build: it remains the final row among
        # the prioritized rows, and notes returns behind it, since a row
        # lacking the marker moves when either move would do.
        order = order_after(PRIORITIZED, focus=104)
        self.assertEqual(order.due(0.3), [])
        swapped(order, False, 1.0)
        self.assertEqual(row_ids(order), [10, 11, 12, 14, 13, 15])
        self.assertEqual(settled(order, 1.2), [(12, 4)])
        self.assertEqual(row_ids(order), [10, 11, 14, 12, 13, 15])

    def test_a_prioritized_row_found_below_the_others_at_the_start_moves_up_to_the_end_of_its_group(self):
        # The daemon starts with build positioned beneath notes and 13, as
        # a hand move or a time without the daemon left it. No indication
        # suggests that build came from another monitor, thus it keeps its
        # place behind mail, at the end of the prioritized rows.
        order = order_after(marked(OUTPUTS, 11, 14))
        self.assertEqual(settled(order, 0.2), [(14, 3)])
        self.assertEqual(row_ids(order), [10, 11, 14, 12, 13, 15])


class BreakerTest(unittest.TestCase):
    def test_moves_that_do_not_settle_stop_until_the_next_key(self):
        # If niri rearranges rows in a manner distinct from what this presumes,
        # or if some other entity continues to shift them back, the daemon must
        # refrain from autonomously shuffling the rows indefinitely. In such a
        # scenario, each move is undone instantly: niri issues a report on the
        # move, followed by the rows as they existed before it.
        logs = []
        order = order_after(reordered(PRIORITIZED, 'DP-1', 10, 12, 11, 14, 13, 15))
        order.log = logs.append
        workspaces = list(order.workspaces.values())
        moves = 0
        for step in range(100):
            intents = order.due(step + 0.5)
            if not intents:
                break
            move = order.plan(intents[0])
            order.sent(intents[0], move, step + 0.5)
            moves += 1
            after_move(order, move, step + 0.6)
            order.event({'WorkspacesChanged': {'workspaces': [dict(w) for w in workspaces]}}, step + 0.7)
        self.assertEqual(moves, 2 * len(workspaces) + 2)
        order.event({'WorkspacesChanged': {'workspaces': [dict(w) for w in workspaces]}}, 150.0)
        self.assertEqual(order.due(150.5), [])
        self.assertEqual(len(logs), 1)
        order.use(160.0)
        intent = order.due(160.1)[0]
        move = order.plan(intent)
        order.sent(intent, move, 160.1)
        after_move(order, move, 160.2)
        order.event({'WorkspacesChanged': {'workspaces': [dict(w) for w in workspaces]}}, 200.0)
        self.assertEqual(order.due(200.5), [('settle',)])


class StubbornNiri(FakeNiri):
    """The stand-in for niri together with another program that moves every moved row straight back.

    niri reports the move and then the move back, as two WorkspacesChanged.
    This is what the breaker is there for: rows that never settle, because
    something fights the daemon or because a niri-git moves rows otherwise
    than the daemon expects.
    """

    def MoveWorkspaceToIndex(self, index, reference):
        before = json.loads(json.dumps(self.rows))
        super().MoveWorkspaceToIndex(index, reference)
        self.changed()
        self.rows = before
        self.changed()


class ReshapedNiri(FakeNiri):
    """The stand-in for a niri that sends a field of its rows or windows otherwise, from its first burst on.

    row(workspace) and window(window) change one row or window in place, in
    every event and reply. A niri-git that drops, renames or retypes a field
    of niri-ipc's Workspace does so on every row it sends, since that struct
    writes all its fields every time (niri-ipc/src/lib.rs at a8562a1 has no
    skip_serializing_if), and every WorkspacesChanged carries all rows. One
    that retypes an Option field only where it is set, such as the name,
    sends rows that cannot be read only while a row has a name, and rows
    that can be read again, on the same stream, once no row has one.
    """

    def __init__(self, path, outputs, active, focus, row=None, window=None):
        self.reshape_row, self.reshape_window = row, window
        super().__init__(path, outputs, active, focus)

    def workspaces(self):
        rows = super().workspaces()
        for row in rows:
            if self.reshape_row:
                self.reshape_row(row)
        return rows

    def window(self, window_id):
        window = super().window(window_id)
        if self.reshape_window:
            self.reshape_window(window)
        return window


class RestartingNiri(FakeNiri):
    """The stand-in for a niri that ends right after it has answered "Workspaces", as during a restart.

    niri removes its socket as it ends (Drop for IpcServer in
    src/ipc/server.rs), so whatever comes next finds no socket.
    """

    def answer(self, request):
        reply = super().answer(request)
        if request == 'Workspaces':
            os.unlink(self.path)
        return reply


class StandInTest(unittest.TestCase):
    """What the stand-in for niri does where the daemon's guarantees rest on its doing it as niri does."""

    def test_an_action_on_a_row_it_no_longer_has_is_handled_and_changes_nothing(self):
        # niri skips a row it fails to locate and answers the action as
        # handled (src/input/mod.rs). A column move that empties a row right
        # between the daemon's drain and its move leads there.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        niri = FakeNiri(path, OUTPUTS, ACTIVE, FOCUS)
        self.addCleanup(niri.close)
        names = niri.names()
        for action in (niri_state.move_to(999, 2), niri_state.unset_name(999), niri_state.set_name(999, 'x')):
            with self.subTest(action=action):
                self.assertEqual(niri_state.request(path, action), {'Ok': 'Handled'})
        self.assertEqual((niri.order(), niri.names()), ([10, 11, 12, 13, 14, 15], names))

    def test_a_closed_stand_in_accepts_nothing_more(self):
        # Under load, the thread that accepts connections could still be on
        # its way into accept() when the socket closed, and the socket of the
        # next test, which got the same descriptor, then took its
        # connections: the closed stand-in answered them, and the next test
        # failed. close() ends that thread before the socket closes.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        niri = FakeNiri(os.path.join(tmp.name, 'niri.sock'), OUTPUTS, ACTIVE, FOCUS)
        niri.close()
        self.assertFalse(niri.thread.is_alive())


class DaemonTest(unittest.TestCase):
    """The daemon against the stand-in for niri, with keys handed to its handler."""

    def start(self, outputs=OUTPUTS, active=ACTIVE, focus=FOCUS, niri=FakeNiri):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'niri.sock')
        self.niri = niri(self.path, outputs, active, focus)
        self.logs, self.logged_at = [], []

        def log(line):
            self.logged_at.append(time.monotonic())
            self.logs.append(line)

        self.daemon = ro.Daemon(self.path, log=log)
        self.thread = threading.Thread(target=self.daemon.run, kwargs={'keyboard': False}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        wait_for(lambda: self.daemon.order.ready() or self.logs)
        # Upon connecting, the focus reported by niri must remain stable
        # for a brief interval, and the initial verification of the
        # groups must be over.
        time.sleep(ro.SETTLE + 0.1)

    def stop(self):
        self.niri.close()
        self.thread.join(5)

    def type(self, state=0, now=None):
        self.daemon.key_event(False, state, A, A, 38, now)
        self.daemon.key_event(True, state, A, A, 38, now)

    def moves(self):
        return [r['Action']['MoveWorkspaceToIndex'] for r in self.niri.actions() if 'MoveWorkspaceToIndex' in r['Action']]

    def quiet(self):
        """Waits long enough for any move to have been sent."""
        time.sleep(ro.STEADY + ro.SETTLE + 0.3)

    def wakeups(self):
        """From now on, the times at which the daemon's main loop wakes up: once for each thing it is handed or has waited for."""
        times, timeout = [], self.daemon.order.timeout
        self.daemon.order.timeout = lambda now: times.append(now) or timeout(now)
        return times

    @contextlib.contextmanager
    def bind(self):
        """Holds the lock while the body runs, as move-column.py does."""
        held = niri_state.take_lock(self.path)
        try:
            yield
        finally:
            os.close(held)

    def switch(self, row_id, window):
        """Switches niri to row_id and window and waits until the daemon has seen that focus for STEADY, so that a key counts."""
        switched = time.monotonic()
        self.niri.switch(row_id, window)
        wait_for(lambda: self.daemon.order.focus == (window, row_id) and self.daemon.order.focus_at >= switched)
        time.sleep(max(self.daemon.order.focus_at + ro.STEADY - time.monotonic(), 0))

    def leave_a_row_in_front(self, window):
        """Moves the column of window into the empty top row while a bind holds the lock past the lock wait.

        That is move-column.py under a slow Mod+Ctrl+Page_Up. The check that
        would put the new row behind the prioritized rows gives up, and
        nothing comes after it that would check again, so the new row stays
        in front of them.
        """
        # A brief wait saves the test two seconds; the actual duration is
        # checked by test_a_lock_held_too_long_leaves_the_rows.
        self.addCleanup(setattr, niri_state, 'LOCK_WAIT', niri_state.LOCK_WAIT)
        niri_state.LOCK_WAIT = 0.2
        with self.bind():
            self.niri.move_column_to_top(window)
            wait_for(lambda: any('kept the lock' in line for line in self.logs))
        self.assertEqual(self.moves(), [])

    def test_typing_moves_the_row_to_the_front(self):
        # notes is at index 3; typing there brings it to 2, and the rows it
        # passes keep their order.
        self.start()
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 12}}])
        self.quiet()
        self.assertEqual(self.niri.order(), [10, 12, 11, 13, 14, 15])
        self.assertEqual(len(self.moves()), 1)

    def test_without_an_empty_top_row_the_prioritized_row_comes_first_and_the_one_typed_into_next(self):
        # As Ditana configures niri, there is no empty row above the others.
        # Typing into notes brings it to index 1, where it stays when it gets
        # the marker, and the next row typed into comes right after it.
        self.start(DITANA)
        self.type()
        wait_for(lambda: self.niri.order() == [12, 11, 13, 14, 15])
        self.assertEqual(ro.toggle_priority(self.path, notify=self.fail), 0)
        self.switch(13, 103)
        self.type()
        wait_for(lambda: self.niri.order() == [12, 13, 11, 14, 15])
        self.quiet()
        self.assertEqual(self.moves(), [{'index': 1, 'reference': {'Id': 12}}, {'index': 2, 'reference': {'Id': 13}}])

    def test_rows_in_order_are_left_alone(self):
        # Starting the daemon on a tidy layout must not cause any movement.
        self.start(PRIORITIZED)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_a_super_combination_does_not_count(self):
        # Mod+letter constitutes a bind; only the plain letter that follows is
        # counted.
        self.start()
        self.type(state=ro.MOD4)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.type()
        wait_for(self.moves)

    def test_a_key_right_after_a_switch_of_rows_does_not_count(self):
        # It could have been typed into the previously focused row; once the
        # focus stays, keys resume counting.
        self.start()
        self.niri.switch(13, 103)
        wait_for(lambda: self.daemon.order.focus == (103, 13))
        self.type(now=self.daemon.order.focus_at + ro.STEADY / 2)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 13}}])

    def test_a_shift_tap_brings_the_row_forward(self):
        # For a row that is accessed solely through reading or manipulated using
        # the mouse.
        self.start()
        self.daemon.key_event(False, 0, SHIFT_L, 0, 50)
        self.daemon.key_event(True, SHIFT_MASK, SHIFT_L, 0, 50)
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 12}}])

    def test_nothing_moves_while_niri_has_no_monitor(self):
        # niri merges the rows into a single list and drops moves. Each
        # output in this context has its prioritized row positioned at
        # the front, yet in the merged list, chat comes after the rows of
        # DP-1.
        outputs = dict(marked(OUTPUTS, 11), **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (22, None, [])]})
        self.start(outputs)
        self.assertEqual(self.niri.actions(), [])
        self.niri.unplug()
        wait_for(self.daemon.order.off)
        self.type()
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_the_prioritized_and_the_other_row_typed_into_last_stand_next_to_each_other(self):
        # mail is prioritized and goes behind build, reaching the end of its
        # group; subsequently, the unnamed row shifts right behind mail,
        # positioning itself at the front of the others. One typically goes
        # from row to row using Mod+Page_Up and Mod+Page_Down, and one step
        # then connects either to the other.
        self.start(PRIORITIZED, focus=101)
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 3, 'reference': {'Id': 11}}])
        self.assertEqual(self.niri.order(), [10, 14, 11, 12, 13, 15])
        self.switch(13, 103)
        self.type()
        wait_for(lambda: len(self.moves()) == 2)
        self.assertEqual(self.moves()[1], {'index': 4, 'reference': {'Id': 13}})
        self.assertEqual(self.niri.order(), [10, 14, 11, 13, 12, 15])

    def test_two_prioritized_rows_used_by_turns_take_one_move_each(self):
        # Typing into mail and build in alternating fashion: each key puts
        # its row immediately behind the other one with a single move, just
        # above the rows lacking the marker, which remain fixed, and the
        # check following each move leaves the rows in their current state.
        # Which of the two rows moves depends on whether that check occurred
        # prior to the next key: as long as it has not, the row typed into
        # earlier continues to lead its group as well.
        self.start(PRIORITIZED, focus=101)
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.niri.order(), [10, 14, 11, 12, 13, 15])
        self.switch(14, 104)
        self.type()
        wait_for(lambda: len(self.moves()) == 2)
        self.assertEqual(self.niri.order(), [10, 11, 14, 12, 13, 15])
        self.switch(11, 101)
        self.type()
        wait_for(lambda: len(self.moves()) == 3)
        self.assertEqual(self.niri.order(), [10, 14, 11, 12, 13, 15])
        self.quiet()
        self.assertEqual(len(self.moves()), 3)
        self.assertEqual(self.niri.order(), [10, 14, 11, 12, 13, 15])

    def test_typing_steadily_behind_a_row_left_in_front_moves_that_row_once(self):
        # A new row stays in front of mail and build (see
        # leave_a_row_in_front), and subsequently, a row positioned behind
        # them is typed into without pause. The new row goes behind the
        # typed one in one single move; no rows shift backward and forward
        # during the typing process.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101, 105]), (14, '★ build', [104]), (13, None, [103]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        self.start(outputs, {'DP-1': 11, 'HDMI-A-1': 21}, focus=105)
        self.leave_a_row_in_front(105)
        top = self.niri.order()[0]
        self.assertEqual(self.niri.order(), [top, 10, 11, 14, 13, 15])
        self.switch(13, 103)
        for _ in range(20):
            self.type()
            time.sleep(0.07)
        self.quiet()
        self.assertEqual(len(self.moves()), 1)
        self.assertEqual(self.niri.order(), [top, 11, 14, 13, 10, 15])

    def test_a_key_that_takes_two_moves_is_finished_by_the_check(self):
        # With notes positioned between build and the typed row, putting
        # that row at the front requires two moves: the move of the new row
        # behind build, followed by the insertion of the typed row in front
        # of it. A single key makes the first move; the check that comes
        # after advances toward the same order and makes the second, instead
        # of allowing the typed row to remain behind notes and the new row.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101, 105]), (14, '★ build', [104]), (12, 'notes', [102]),
                            (13, None, [103]), (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        self.start(outputs, {'DP-1': 11, 'HDMI-A-1': 21}, focus=105)
        self.leave_a_row_in_front(105)
        top = self.niri.order()[0]
        self.switch(13, 103)
        self.type()
        wait_for(self.moves)
        self.quiet()
        self.assertEqual(self.niri.order(), [top, 11, 14, 13, 10, 12, 15])
        self.assertEqual(len(self.moves()), 2)

    def test_a_row_in_front_that_niri_removes_is_forgotten(self):
        # Positioning 13 at the front takes two moves (refer to the test
        # above), and right after the first move, its sole column ascends into
        # notes, with the focus (move-column.py under Mod+Ctrl+Page_Up). niri
        # removes the emptied row once the switch animation concludes, or as
        # soon as any row shifts before that; in this case, the check moves the
        # emptied row itself. The removed row continues to precede the others
        # for the daemon until the next check, and a key typed into notes
        # before that check will encounter it there. Neither the key nor the
        # check may terminate the daemon, and the row must not stay in its
        # bookkeeping.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101, 105]), (14, '★ build', [104]), (12, 'notes', [102]),
                            (13, None, [103]), (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        self.start(outputs, {'DP-1': 11, 'HDMI-A-1': 21}, focus=105)
        self.leave_a_row_in_front(105)
        top = self.niri.order()[0]
        self.switch(13, 103)
        self.type()
        wait_for(self.moves)
        with self.bind():
            self.niri.move_column_into(103, 12)
        wait_for(lambda: 13 not in self.niri.order())
        self.type()
        wait_for(lambda: self.niri.order() == [top, 11, 14, 12, 10, 15])
        self.quiet()
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.moves()[-1], {'index': 4, 'reference': {'Id': 12}})
        self.assertEqual(self.daemon.order.front, {})
        self.assertEqual(self.daemon.order.arrived, {})

    def test_a_key_due_right_after_a_move_of_its_own_waits_for_niri_to_report_it(self):
        # build gains the marker, and move-column.py (Mod+Ctrl+Page_Up, running
        # slowly) moves its focused column upward into the unnamed row and
        # maintains the lock when the check for the gain is due; a key typed
        # into that row is also due once the lock is released. The check moves
        # build to the front first. niri responds to that move before reporting
        # the rows, and the stand-in allows 50 ms to pass between, ensuring the
        # daemon handles the key before the report in every run, not just
        # occasionally. Planned on the rows without the check's move, the key
        # would put its row ahead of build, and the next check would then move
        # it back.
        outputs = {'DP-1': [(10, None, []), (11, 'mail', [101]), (13, None, [103]), (14, 'build', [104, 105]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        self.start(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.niri.lag = 0.05
        self.assertEqual(ro.toggle_priority(self.path, notify=self.fail), 0)
        with self.bind():
            self.niri.move_column_into(104, 13)
            # The check notes the gain once it is due, and subsequently waits
            # for the lock.
            wait_for(lambda: 14 in self.daemon.order.front)
            self.type()
            time.sleep(ro.STEADY + 0.05)
        self.quiet()
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 14}}, {'index': 3, 'reference': {'Id': 13}}])
        self.assertEqual(self.niri.order(), [10, 14, 13, 11, 15])

    def test_a_new_row_in_front_of_the_prioritized_rows_moves_behind_them(self):
        # Shifting a column into the empty row situated at the top prompts
        # niri to insert a new top row, leaving the column's row at 2, before
        # mail and build.
        self.start(PRIORITIZED, {'DP-1': 13, 'HDMI-A-1': 21}, focus=103)
        self.niri.move_column_to_top(103)
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 4, 'reference': {'Id': 10}}])
        self.quiet()
        self.assertEqual(self.niri.order()[1:4], [11, 14, 10])
        self.assertEqual(len(self.moves()), 1)

    def test_a_row_that_gets_the_marker_right_behind_the_prioritized_rows_stays(self):
        # Prioritizing the row currently in view counts as its use. This
        # row is usually the one most recently typed into, the first one
        # among the remaining rows, and it ends up as the final entry in
        # the prioritized rows without requiring a move.
        self.start(PRIORITIZED)
        self.assertEqual(ro.toggle_priority(self.path, notify=self.fail), 0)
        wait_for(lambda: self.daemon.order.workspaces.get(12, {}).get('name') == '★ notes')
        self.quiet()
        self.assertEqual(self.moves(), [])
        self.assertEqual(self.niri.order(), [10, 11, 14, 12, 13, 15])

    def test_a_row_that_gets_the_marker_further_down_moves_to_the_end_of_the_prioritized_rows(self):
        # Prioritizing the row currently in view counts as its use: notes,
        # behind 13, goes right behind build.
        self.start(reordered(PRIORITIZED, 'DP-1', 10, 11, 14, 13, 12, 15))
        self.assertEqual(ro.toggle_priority(self.path, notify=self.fail), 0)
        wait_for(self.moves)
        self.quiet()
        self.assertEqual(self.moves(), [{'index': 4, 'reference': {'Id': 12}}])
        self.assertEqual(self.niri.order(), [10, 11, 14, 12, 13, 15])

    def test_a_row_that_loses_the_marker_moves_behind_the_prioritized_rows(self):
        # mail leaves the group and takes the position of the first among the
        # others.
        self.start(PRIORITIZED, focus=101)
        self.assertEqual(ro.toggle_priority(self.path, notify=self.fail), 0)
        wait_for(self.moves)
        self.assertEqual(self.niri.order(), [10, 14, 11, 12, 13, 15])

    def test_a_command_typed_into_a_prioritized_row_that_prioritizes_another_moves_nothing(self):
        # The Return that executes the niri msg action set-workspace-name
        # for notes is a key within build, and niri renames notes right
        # after it: the key becomes due before the check on the gain and
        # accounts for the gain in the same way that check does, thus
        # neither moves a row (see MarkerTest).
        self.start(PRIORITIZED, focus=104)
        self.type()
        reply = niri_state.request(self.path, {'Action': {'SetWorkspaceName': {'name': '★ notes',
                                                                               'workspace': {'Id': 12}}}})
        self.assertEqual(reply, {'Ok': 'Handled'})
        wait_for(lambda: (self.daemon.order.names or {}).get(12) == '★ notes')
        self.quiet()
        self.assertEqual(self.moves(), [])
        self.assertEqual(self.niri.order(), [10, 11, 14, 12, 13, 15])

    def test_prioritized_rows_that_a_monitor_leaves_behind_join_at_the_top_in_their_order(self):
        # HDMI-A-1 departs, and chat and news arrive behind notes (see
        # JoinTest): two actions by the daemon put them at the top of the
        # prioritized rows, in their original sequence, and no further
        # movement occurs afterwards.
        outputs = {'DP-1': [(10, None, []), (11, '★ mail', [101]), (12, 'notes', [102]), (15, None, [])],
                   'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, '★ news', [203]), (22, None, [])]}
        self.start(outputs)
        self.niri.remove_output('HDMI-A-1')
        wait_for(lambda: len(self.moves()) == 2)
        self.quiet()
        self.assertEqual(len(self.moves()), 2)
        self.assertEqual(self.niri.order(), [10, 21, 23, 11, 12, 15])

    def test_a_key_in_a_prioritized_row_moved_over_with_the_focus_moves_nothing(self):
        # niri msg action move-workspace-to-monitor takes build, the row
        # currently in focus, to HDMI-A-1, directly beneath chat, and build
        # keeps the focus (see JoinTest). A key typed into it 0.12 s after
        # the move remains in waiting state for its 0.1 s when the check
        # comes due, and neither the check nor the key alters build's
        # position: it stands at the end of the prioritized rows there
        # already.
        outputs = dict(PRIORITIZED, **{'HDMI-A-1': [(20, None, []), (21, '★ chat', [201]), (23, None, [203]),
                                                    (22, None, [])]})
        self.start(outputs, {'DP-1': 14, 'HDMI-A-1': 21}, focus=104)
        self.niri.move_workspace_to_monitor('HDMI-A-1')
        wait_for(lambda: self.daemon.order.workspaces.get(14, {}).get('output') == 'HDMI-A-1')
        time.sleep(0.12)
        self.type()
        self.quiet()
        self.assertEqual(self.moves(), [])
        self.assertEqual(self.niri.order('HDMI-A-1'), [20, 21, 14, 23, 22])

    def test_connects_again_when_niri_drops_the_stream(self):
        # niri ends the stream of a reader that falls behind; the daemon must
        # proceed with a fresh one.
        self.start()
        self.niri.drop_streams()
        wait_for(lambda: self.niri.stream_count == 2)
        wait_for(self.daemon.order.ready)
        time.sleep(ro.STEADY + 0.05)
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 12}}])

    def test_an_event_of_an_unknown_shape_does_not_end_the_daemon(self):
        # niri-git has the ability to modify the fields of an event; the
        # daemon must report this and proceed to the next one.
        self.start()
        with self.niri.lock:
            self.niri.push({'WindowOpenedOrChanged': {'win': {}}})
        wait_for(lambda: self.logs)
        self.assertIn('WindowOpenedOrChanged', self.logs[0])
        self.type()
        wait_for(self.moves)

    def unreadable(self, reshape, error):
        """A niri that sends a field of all its rows otherwise (reshape changes one row): the daemon stays, moves nothing and sleeps."""
        # From readable rows, the daemon would move build to the front, then
        # notes for the key, and finally the new row behind build.
        self.start(marked(OUTPUTS, 14), niri=functools.partial(ReshapedNiri, row=reshape))
        wakeups = self.wakeups()
        self.type()
        time.sleep(ro.STEADY + 0.05)
        self.niri.move_column_to_top(102)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.logs, [f'cannot read a WorkspacesChanged event: {error}'] * 2)
        # The key, the rows, and the window that niri transmits following the
        # column's movement trigger the main loop to awaken three times; a loop
        # with nothing to wait for would awaken continuously.
        self.assertLessEqual(len(wakeups), 5)

    # niri-git might discard or rename a field within its rows, or change
    # its type, and then does so in every event (see ReshapedNiri). The
    # daemon reads the rows long after their event, thus verifying them
    # upon arrival. Rows it cannot read it ignores: it writes only the
    # kind of error and performs no moves.

    def test_rows_without_a_name_move_nothing(self):
        self.unreadable(lambda w: w.pop('name'), 'KeyError')

    def test_rows_without_an_index_move_nothing(self):
        self.unreadable(lambda w: w.pop('idx'), 'KeyError')

    def test_rows_without_an_output_move_nothing(self):
        self.unreadable(lambda w: w.pop('output'), 'KeyError')

    def test_rows_with_the_index_as_a_string_move_nothing(self):
        self.unreadable(lambda w: w.update(idx=str(w['idx'])), 'TypeError')

    def test_rows_with_the_name_as_a_number_move_nothing(self):
        self.unreadable(lambda w: w.update(name=w['idx']), 'TypeError')

    def test_rows_with_the_output_as_an_object_move_nothing(self):
        self.unreadable(lambda w: w.update(output={'name': w['output']}), 'TypeError')

    def test_rows_that_can_be_read_again_move_rows_again(self):
        # A niri-git that sends the name as an object when a row possesses
        # one: the one named row makes every list of rows unreadable, until
        # its name is removed (Mod+N with an empty answer).
        outputs = {'DP-1': [(10, None, []), (11, None, [101]), (12, 'notes', [102]), (13, None, [103]),
                            (15, None, [])], 'HDMI-A-1': OUTPUTS['HDMI-A-1']}
        self.start(outputs, {'DP-1': 13, 'HDMI-A-1': 21}, focus=103, niri=functools.partial(
            ReshapedNiri, row=lambda w: w['name'] is not None and w.update(name={'text': w['name']})))
        self.assertEqual(self.logs, ['cannot read a WorkspacesChanged event: TypeError'])
        self.assertFalse(self.daemon.order.ready())
        reply = niri_state.request(self.path, {'Action': {'UnsetWorkspaceName': {'reference': {'Id': 12}}}})
        self.assertEqual(reply, {'Ok': 'Handled'})
        wait_for(self.daemon.order.ready)
        time.sleep(ro.STEADY + 0.05)
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 13}}])

    def test_windows_with_their_row_as_an_object_count_for_no_row(self):
        # niri-git may change the type of a window's row as well. The daemon
        # interprets it as if it were absent, leaving the window on no row:
        # a key there triggers no movement, and the check of the groups
        # continues to operate on the rows, here moving build to the front.
        self.start(marked(OUTPUTS, 14), niri=functools.partial(
            ReshapedNiri, window=lambda w: w.update(workspace_id={'Id': w['workspace_id']})))
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 14}}])
        self.type()
        self.quiet()
        self.assertEqual(len(self.moves()), 1)
        self.assertTrue(self.thread.is_alive())
        self.assertEqual(self.logs, [])

    def test_windows_whose_focus_flag_has_another_type_count_as_unfocused(self):
        # A niri-git that sends is_focused as "true" or "false":
        # interpreted according to its truth value, a background window
        # altering its title would assume focus, and the key would move
        # its row rather than the one currently in view.
        self.start(niri=functools.partial(ReshapedNiri, window=lambda w: w.update(
            is_focused='true' if w['is_focused'] else 'false')))
        self.switch(13, 103)
        with self.niri.lock:
            self.niri.push({'WindowOpenedOrChanged': {'window': dict(self.niri.window(104), title='make')}})
        wait_for(lambda: self.daemon.order.windows[104]['title'] == 'make')
        time.sleep(ro.STEADY + 0.05)
        self.type()
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 13}}])

    def test_ends_once_niri_is_gone(self):
        # Each niri instance runs one daemon; a new niri starts its own.
        self.start()
        self.niri.close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_moves_wait_for_the_lock_of_the_binds(self):
        # move-column.py reads the rows and then moves; a move in between
        # would cause it to operate on stale indices.
        self.start()
        with self.bind():
            self.type()
            time.sleep(ro.STEADY + 0.3)
            self.assertEqual(self.niri.actions(), [])
        wait_for(self.moves)
        self.assertEqual(self.moves(), [{'index': 2, 'reference': {'Id': 12}}])

    def test_a_switch_of_rows_while_waiting_for_the_lock_cancels_the_move(self):
        # A bind holding the lock may switch rows; the row that was typed
        # in is then no longer the one in view, and the key no longer
        # counts.
        self.start()
        with self.bind():
            self.type()
            time.sleep(ro.STEADY + 0.1)
            self.niri.switch(13, 103)
            time.sleep(0.1)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_keys_between_a_dropped_stream_and_the_next_one_do_not_count(self):
        # What the daemon retained might be stale once niri dropped the
        # stream; it begins anew with the next one.
        self.start()
        self.niri.drop_streams()
        wait_for(lambda: not self.daemon.order.ready())
        self.type()
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_a_lock_held_too_long_leaves_the_rows(self):
        # The helpers that a key binding starts give up after two seconds as
        # well; a hung one must delay the daemon no longer than that, and not
        # permanently.
        self.start()
        with self.bind():
            typed = time.monotonic()
            self.type()
            wait_for(lambda: any('kept the lock' in line for line in self.logs))
            waited = self.logged_at[next(i for i, line in enumerate(self.logs) if 'kept the lock' in line)] - typed
            # The key comes due STEADY after it was typed, and from then on
            # the daemon waits for the lock.
            self.assertGreaterEqual(waited, ro.STEADY + niri_state.LOCK_WAIT)
            self.assertEqual(self.niri.actions(), [])
        self.type()
        wait_for(self.moves)

    def test_moves_of_its_own_that_never_stick_stop_after_the_bound(self):
        # The breaker counts the moves the daemon performs independently,
        # that is, those of the check. Each of them is reversed immediately
        # here, which would cause the check to move the same row
        # indefinitely; after two moves per row and two additional ones, it
        # stops and reports this once.
        outputs = {'DP-1': [(10, None, []), (12, 'notes', [102]), (11, '★ mail', [101]), (15, None, [])]}
        self.start(outputs, {'DP-1': 12}, focus=102, niri=StubbornNiri)
        wait_for(lambda: any('do not settle' in line for line in self.logs), timeout=10)
        self.quiet()
        self.assertEqual(len(self.moves()), 2 * 4 + 2)
        self.assertEqual(sum('do not settle' in line for line in self.logs), 1)

    def test_the_lock_is_released_after_each_move(self):
        # The binds must obtain the lock right after a move by the daemon.
        self.start()
        self.type()
        wait_for(self.moves)
        wait_for(self.lock_free, timeout=1)

    def lock_free(self):
        held = niri_state.take_lock(self.path, 0)
        if held is not None:
            os.close(held)
        return held is not None


class ToggleTest(unittest.TestCase):
    """row-order.py toggle-priority against the stand-in for niri."""

    def start(self, outputs=OUTPUTS, active=ACTIVE, focus=FOCUS, niri=FakeNiri):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'niri.sock')
        self.niri = niri(self.path, outputs, active, focus)
        self.addCleanup(self.niri.close)
        self.notes = []

    def toggle(self):
        return ro.toggle_priority(self.path, notify=self.notes.append)

    def test_the_focused_row_is_toggled_when_it_is_on_the_second_output(self):
        # The bind acts on the row currently in focus. With focus set on
        # HDMI-A-1, DP-1 continues to maintain its own active row, and niri
        # lists it first.
        outputs = dict(OUTPUTS, **{'HDMI-A-1': [(20, None, []), (21, 'chat', [201]), (23, None, [203]), (22, None, [])]})
        self.start(outputs, focus=201)
        self.assertEqual(self.toggle(), 0)
        self.assertEqual(self.niri.names()[21], '★ chat')
        self.assertEqual(self.niri.names()[12], 'notes')

    def test_a_toggle_adds_the_marker_and_a_second_one_takes_it_away(self):
        # The same bind operates in both ways; the row is referred to by its
        # id, ensuring that a name resembling a number cannot be read as an
        # index.
        self.start()
        self.assertEqual(self.toggle(), 0)
        self.assertEqual(self.niri.names()[12], '★ notes')
        self.assertEqual(self.toggle(), 0)
        self.assertEqual(self.niri.names()[12], 'notes')
        self.assertEqual(self.niri.actions()[0], {'Action': {'SetWorkspaceName': {
            'name': '★ notes', 'workspace': {'Id': 12}}}})
        self.assertEqual(self.notes, [])

    def test_an_unnamed_row_is_refused(self):
        # A row gains priority via its name; without a name, there is
        # nothing upon which to put the marker, and the rationale must
        # become evident.
        self.start(focus=103)
        self.assertEqual(self.toggle(), 1)
        self.assertEqual(self.niri.actions(), [])
        # The row is identified by niri's index, which the bar, the naming
        # dialog and Mod+4 go by; the empty row at the top counts.
        self.assertEqual(self.notes, ['Workspace 4 has no name; only a named one can be prioritized (Super+N names it).'])

    def test_a_name_another_row_carries_is_refused(self):
        # niri ignores such a name without comment, performing comparisons on
        # ASCII characters irrespective of case; the toggle would appear to
        # have no effect.
        self.start(marked(dict(OUTPUTS, **{'HDMI-A-1': [(20, None, []), (21, 'NOTES', [201]), (23, None, [203]),
                                                      (22, None, [])]}), 21))
        self.assertEqual(self.toggle(), 1)
        self.assertEqual(self.niri.actions(), [])
        # The row that carries the name is numbered on its own monitor.
        self.assertEqual(self.notes, ['Workspace 2 on HDMI-A-1 is already called ★ NOTES.'])

    def test_rows_that_cannot_be_read_change_nothing(self):
        # A niri-git that sends the index as a string: the toggle could not
        # say which row it refuses, and fails instead.
        self.start(focus=103, niri=functools.partial(ReshapedNiri, row=lambda w: w.update(idx=str(w['idx']))))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.toggle(), 1)
        self.assertIn('TypeError: idx', err.getvalue())
        self.assertEqual((self.niri.actions(), self.notes), ([], []))

    def test_a_name_that_differs_in_other_letters_is_no_duplicate(self):
        # niri leaves the case of letters outside the ASCII range alone: Ä is
        # not ä.
        outputs = {'DP-1': [(10, None, []), (12, 'ärger', [102]), (15, None, [])],
                   'HDMI-A-1': [(20, None, []), (21, '★ Ärger', [201]), (22, None, [])]}
        self.start(outputs)
        self.assertEqual(self.toggle(), 0)
        self.assertEqual(self.niri.names()[12], '★ ärger')

    def test_taking_the_marker_away_is_refused_when_the_bare_name_is_taken(self):
        # The way back must not be silently ignored either.
        outputs = {'DP-1': [(10, None, []), (12, '★ notes', [102]), (13, 'Notes', [103]), (15, None, [])]}
        self.start(outputs, {'DP-1': 12})
        self.assertEqual(self.toggle(), 1)
        self.assertEqual(self.niri.actions(), [])
        self.assertIn('already called Notes', self.notes[0])

    def test_a_row_called_only_by_the_marker_loses_its_name(self):
        # Without the marker, such a row has no name left; an empty name is not
        # one niri should keep.
        outputs = {'DP-1': [(10, None, []), (12, '★ ', [102]), (15, None, [])]}
        self.start(outputs, {'DP-1': 12})
        self.assertEqual(self.toggle(), 0)
        self.assertEqual(self.niri.actions(), [{'Action': {'UnsetWorkspaceName': {'reference': {'Id': 12}}}}])

    def test_without_a_monitor_the_toggle_does_nothing(self):
        # niri then focuses no row, and there is nothing to toggle.
        self.start()
        self.niri.unplug()
        self.assertEqual(self.toggle(), 1)
        self.assertEqual(self.niri.actions(), [])

    def test_without_niri_the_toggle_fails_quietly(self):
        # A key pressed while niri ends must not result in a traceback,
        # whether niri is gone already or goes between two requests.
        self.start(niri=RestartingNiri)
        for path in (self.path, '/nonexistent/niri.sock'):
            with self.subTest(path=path), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(ro.toggle_priority(path, notify=self.fail), 1)
            self.assertIn('cannot toggle the priority: FileNotFoundError', err.getvalue())


class NotifyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = tmp.name
        self.record = os.path.join(tmp.name, 'calls')
        path = os.environ.get('PATH', '')
        self.addCleanup(os.environ.__setitem__, 'PATH', path)

    def fake_notify_send(self):
        script = os.path.join(self.bin, 'notify-send')
        with open(script, 'w') as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {self.record}\n')
        os.chmod(script, 0o755)

    def test_a_refusal_shows_as_a_notification(self):
        # The toggle is triggered by a bind, where nobody reads stderr; markup
        # within a name must not break the notification.
        self.fake_notify_send()
        os.environ['PATH'] = self.bin
        with contextlib.redirect_stderr(io.StringIO()):
            ro.notify('Workspace 2 on DP-1 is already called a<b')
        with open(self.record) as f:
            self.assertEqual(f.read().splitlines(), ['--app-name=Workspaces', 'Priority unchanged',
                                                     'Workspace 2 on DP-1 is already called a&lt;b'])

    def test_without_notify_send_nothing_is_called(self):
        # Not all systems possess it; the refusal appears solely on stderr in
        # such cases.
        os.environ['PATH'] = self.bin
        with contextlib.redirect_stderr(io.StringIO()) as err:
            ro.notify('Workspace 3 has no name')
        self.assertFalse(os.path.exists(self.record))
        self.assertIn('Workspace 3 has no name', err.getvalue())


class InstanceTest(unittest.TestCase):
    def test_a_second_daemon_for_the_same_niri_does_not_start(self):
        # Started twice for the same niri (for example, manually), two
        # daemons would result in each move being handled twice. The
        # second one terminates immediately, while the first continues
        # operating on its single event stream.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        niri = FakeNiri(path, OUTPUTS, ACTIVE, FOCUS)
        self.addCleanup(niri.close)
        env = dict(os.environ, NIRI_SOCKET=path)
        first = subprocess.Popen([sys.executable, '-B', SCRIPT], env=env, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        self.addCleanup(first.wait, 5)
        self.addCleanup(first.kill)
        wait_for(lambda: niri.stream_count == 1)
        second = run('row-order.py', NIRI_SOCKET=path)
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, '', ''))
        self.assertIsNone(first.poll())
        self.assertEqual((niri.stream_count, len(niri.streams)), (1, 1))
        niri.close()
        self.assertEqual(first.wait(5), 0)


class CoreDumpTest(unittest.TestCase):
    """A crash of the daemon writes no core dump, which would hold the key typed last; Ditana's Developer profile leaves core dumps on."""

    def test_the_daemon_as_niri_starts_it_has_no_room_for_a_core_file(self):
        # The size of a core file is down to 0, for good: the hard limit as
        # well, which the process cannot raise again. It is down before the
        # daemon follows niri, and so before the first key can come.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        niri = FakeNiri(path, OUTPUTS, ACTIVE, FOCUS)
        self.addCleanup(niri.close)
        daemon = subprocess.Popen([sys.executable, '-B', SCRIPT], env=dict(os.environ, NIRI_SOCKET=path),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(daemon.wait, 5)
        self.addCleanup(daemon.kill)
        wait_for(lambda: niri.stream_count == 1)
        with open(f'/proc/{daemon.pid}/limits') as f:
            limit = next(line.split()[4:6] for line in f if line.startswith('Max core file size'))
        self.assertEqual(limit, ['0', '0'])

    def test_no_core_dump_leaves_the_process_undumpable(self):
        # Whatever the kernel's core_pattern names, a process that is not
        # dumpable gets no core dump at all. In a process of its own, since
        # neither can be undone in this one.
        code = (f'import ctypes, resource, sys; sys.path.insert(0, {os.path.dirname(os.path.abspath(__file__))!r}); '
                f'import niri_stand_in; niri_stand_in.load("row-order.py").no_core_dump(); '
                f'print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0), *resource.getrlimit(resource.RLIMIT_CORE))')
        done = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=10)
        # PR_GET_DUMPABLE (3) answers 0 for a process that is not dumpable.
        self.assertEqual((done.stdout.split(), done.stderr), (['0', '0', '0'], ''))


DBUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


class FakeA11y:
    """A stand-in for niri's accessibility interface on a private bus.

    It owns org.freedesktop.a11y.Manager, answers WatchKeyboard and records
    who called it with which signature, and sends KeyEvents to those callers
    as unicast signals, as niri does. Without answer, it records the call
    and answers nothing, as a niri that hangs.
    """

    def __init__(self, address, early=(), answer=True):
        from jeepney import message_bus
        from jeepney.io.blocking import Proxy, open_dbus_connection
        self.conn = open_dbus_connection(address)
        Proxy(message_bus, self.conn).RequestName(ro.A11Y_NAME, 4)
        self.send_lock = threading.Lock()
        self.calls = []
        # Keys to send between taking a watcher on and replying to it, as
        # niri can: it registers the watcher first and then responds
        # afterwards.
        self.early = list(early)
        self.answer = answer
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        from jeepney import HeaderFields, MessageType, new_method_return
        while True:
            try:
                message = self.conn.receive()
            except (OSError, ValueError):
                return
            fields = message.header.fields
            if message.header.message_type == MessageType.method_call and fields.get(HeaderFields.member) == 'WatchKeyboard':
                self.calls.append((fields[HeaderFields.sender], fields.get(HeaderFields.signature, '')))
                for body in self.early:
                    self.key(*body)
                if self.answer:
                    with self.send_lock:
                        self.conn.send(new_method_return(message))

    def key(self, *body, conn=None):
        from jeepney import DBusAddress, HeaderFields, new_signal
        for watcher, _ in self.calls:
            signal = new_signal(DBusAddress(ro.A11Y_PATH, interface=ro.A11Y_KEYBOARD), 'KeyEvent', 'buuuq', body)
            signal.header.fields[HeaderFields.destination] = watcher
            with self.send_lock:
                (conn or self.conn).send(signal)


class Handler:
    """Records what watch_keyboard hands on."""

    def __init__(self):
        self.keys, self.resets = [], 0

    def key_event(self, *body):
        self.keys.append(body)

    def reset_keys(self):
        self.resets += 1


@unittest.skipUnless(shutil.which('dbus-daemon') and importlib.util.find_spec('jeepney'),
                     'needs dbus-daemon for a private bus and python-jeepney')
class KeyboardWatchTest(unittest.TestCase):
    """The keyboard watch on a private bus; the session bus is never touched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.config = os.path.join(tmp.name, 'bus.conf')
        with open(self.config, 'w') as f:
            f.write(DBUS_CONFIG.format(socket=os.path.join(tmp.name, 'bus')))
        self.start_bus()

    def start_bus(self, early=(), a11y=True, answer=True):
        bus = subprocess.Popen(['dbus-daemon', '--config-file', self.config, '--nofork', '--print-address'],
                               stdout=subprocess.PIPE, text=True)
        self.addCleanup(bus.stdout.close)
        self.addCleanup(bus.wait, 5)
        self.addCleanup(bus.terminate)
        self.bus = bus
        self.address = bus.stdout.readline().strip()
        if a11y:
            self.a11y = FakeA11y(self.address, early, answer)
            self.addCleanup(self.a11y.conn.close)

    def received(self):
        """Has jeepney's DBusConnection.recv_until_filtered, which hands the watch each message, record what it does.

        Returns two lists: for each call, how many messages it had handed
        on when the call came, and for each message it handed on, a weak
        reference to it.
        """
        from jeepney.io.blocking import DBusConnection
        receive = DBusConnection.recv_until_filtered
        calls, messages = [], []

        def recv_until_filtered(conn, queue, **kwargs):
            calls.append(len(messages))
            message = receive(conn, queue, **kwargs)
            messages.append(weakref.ref(message))
            return message
        self.addCleanup(setattr, DBusConnection, 'recv_until_filtered', receive)
        DBusConnection.recv_until_filtered = recv_until_filtered
        return calls, messages

    def watch(self, handler, log=None):
        environ = dict(os.environ)
        self.addCleanup(os.environ.update, environ)
        os.environ['DBUS_SESSION_BUS_ADDRESS'] = self.address
        threading.Thread(target=ro.watch_keyboard, args=(handler, log or [].append), daemon=True).start()
        wait_for(lambda: self.a11y.calls)

    def test_watches_with_no_arguments_and_gets_niris_key_events(self):
        # WatchKeyboard takes no arguments; niri subsequently transmits each key
        # as a unicast KeyEvent (b, u, u, u, q), which does not require a match
        # rule.
        handler = Handler()
        self.watch(handler)
        self.assertEqual(self.a11y.calls[0][1], '')
        self.a11y.key(False, 0, A, A, 38)
        self.a11y.key(True, 0, A, A, 38)
        wait_for(lambda: len(handler.keys) == 2)
        self.assertEqual(handler.keys, [(False, 0, A, A, 38), (True, 0, A, A, 38)])

    def test_key_events_from_another_sender_are_ignored(self):
        # Any client connected to the bus may emit a signal to the
        # daemon; solely the one that responded to WatchKeyboard is niri.
        from jeepney.io.blocking import open_dbus_connection
        handler = Handler()
        self.watch(handler)
        other = open_dbus_connection(self.address)
        self.addCleanup(other.close)
        self.a11y.key(False, 0, SPACE, SPACE, 65, conn=other)
        self.a11y.key(False, 0, A, A, 38)
        wait_for(lambda: handler.keys)
        time.sleep(0.2)
        self.assertEqual(handler.keys, [(False, 0, A, A, 38)])

    def test_keys_sent_before_the_reply_to_watchkeyboard_are_kept(self):
        # niri registers the watcher prior to responding, enabling keys to
        # arrive before the reply; jeepney's filter would keep only the
        # last.
        self.bus.terminate()
        self.bus.wait(5)
        self.start_bus(early=[(False, 0, A, A, 38), (True, 0, A, A, 38)])
        handler = Handler()
        self.watch(handler)
        wait_for(lambda: len(handler.keys) == 2)
        self.assertEqual(handler.keys, [(False, 0, A, A, 38), (True, 0, A, A, 38)])

    def test_without_niris_accessibility_interface_it_says_so_once(self):
        # A niri that does not run as the session leaves no one to answer;
        # the watch continues attempting, silently.
        self.bus.terminate()
        self.bus.wait(5)
        self.start_bus(a11y=False)
        self.addCleanup(setattr, ro, 'RETRY', ro.RETRY)
        ro.RETRY = (0.05,)
        logs = []
        environ = dict(os.environ)
        self.addCleanup(os.environ.update, environ)
        os.environ['DBUS_SESSION_BUS_ADDRESS'] = self.address
        threading.Thread(target=ro.watch_keyboard, args=(Handler(), logs.append), daemon=True).start()
        wait_for(lambda: logs)
        time.sleep(0.3)
        self.assertEqual(len(logs), 1)
        self.assertIn('WatchKeyboard', logs[0])

    def test_a_failing_handler_does_not_quote_the_key(self):
        # An error message might transport the key into a log; only its kind is
        # written, and the watch continues.
        class Failing(Handler):
            def key_event(self, *body):
                super().key_event(*body)
                raise ValueError(f'cannot handle {body}')

        handler, logs = Failing(), []
        self.watch(handler, logs.append)
        self.a11y.key(False, 0, A, A, 38)
        self.a11y.key(True, 0, A, A, 38)
        # The line is emitted following the handler's failure, which
        # occurs after the key was recorded.
        wait_for(lambda: len(logs) == 2)
        self.assertEqual(logs, ['a key event failed: ValueError'] * 2)

    def test_a_key_event_is_let_go_once_it_has_been_handed_on(self):
        # Kept until the next one, it would hold the key typed last for as
        # long as nothing else is typed, ready for a core dump or for whoever
        # reads the memory of the process. The event is gone by the time the
        # watch waits for the next one.
        calls, messages = self.received()
        handler = Handler()
        self.watch(handler)
        self.a11y.key(False, 0, A, A, 38)
        wait_for(lambda: handler.keys and calls[-1:] == [1])
        self.assertIsNone(messages[0]())

    def test_an_error_while_reading_keys_is_logged_by_its_kind_alone(self):
        # Once keys come in, an error that is not the system's own may come
        # from reading a key event and quote the key. The line in the journal
        # names its kind, and the watch goes on.
        from jeepney.io.blocking import DBusConnection
        receive = DBusConnection.recv_until_filtered
        calls = []

        def recv_until_filtered(conn, queue, **kwargs):
            calls.append(None)
            if len(calls) == 2:
                raise ValueError(f"cannot read the key 'a' ({A:#x}, keycode 38)")
            return receive(conn, queue, **kwargs)
        self.addCleanup(setattr, DBusConnection, 'recv_until_filtered', receive)
        DBusConnection.recv_until_filtered = recv_until_filtered
        self.addCleanup(setattr, ro, 'RETRY', ro.RETRY)
        ro.RETRY = (0.05,)
        handler, logs = Handler(), []
        self.watch(handler, logs.append)
        self.a11y.key(False, 0, A, A, 38)
        wait_for(lambda: 'watching the keyboard again' in logs)
        self.assertEqual(logs, ['cannot watch the keyboard: ValueError', 'watching the keyboard again'])

    def test_an_error_while_reading_keys_lets_go_of_the_event_before_the_wait(self):
        # The error keeps the frames it passed through, and with them what
        # they held of the event that was being read, until it goes. The
        # watch waits up to 30 s before it watches again, and the error is
        # gone by then.
        from jeepney.io.blocking import DBusConnection
        receive = DBusConnection.recv_until_filtered
        read = []

        def recv_until_filtered(conn, queue, **kwargs):
            message = receive(conn, queue, **kwargs)
            if not read:
                read.append(weakref.ref(message))
                raise ValueError('cannot read a key event')
            return message
        self.addCleanup(setattr, DBusConnection, 'recv_until_filtered', receive)
        DBusConnection.recv_until_filtered = recv_until_filtered
        self.addCleanup(setattr, ro, 'RETRY', ro.RETRY)
        ro.RETRY = (1,)
        logs = []
        self.watch(Handler(), logs.append)
        self.a11y.key(False, 0, A, A, 38)
        wait_for(lambda: logs)
        time.sleep(0.3)
        self.assertEqual(logs, ['cannot watch the keyboard: ValueError'])
        self.assertIsNone(read[0]())

    def test_a_watch_that_niri_does_not_answer_says_so(self):
        # A niri that hangs answers nothing, and jeepney's TimeoutError has no
        # text of its own: the line in the journal ended right after "cannot
        # watch the keyboard:".
        self.bus.terminate()
        self.bus.wait(5)
        self.start_bus(answer=False)
        for name, value in (('WATCH_WAIT', 0.1), ('RETRY', (0.05,))):
            self.addCleanup(setattr, ro, name, getattr(ro, name))
            setattr(ro, name, value)
        logs = []
        self.watch(Handler(), logs.append)
        wait_for(lambda: logs)
        self.assertEqual(logs, ['cannot watch the keyboard: WatchKeyboard: no answer within 0.1 s'])

    def test_an_error_without_a_text_of_its_own_is_named_by_its_kind(self):
        # Rather than a line that ends after "cannot watch the keyboard:".
        logs = []
        self.addCleanup(setattr, ro, 'RETRY', ro.RETRY)
        ro.RETRY = (0.05,)
        with mock.patch('jeepney.io.blocking.open_dbus_connection', side_effect=ConnectionResetError()):
            threading.Thread(target=ro.watch_keyboard, args=(Handler(), logs.append), daemon=True).start()
            wait_for(lambda: logs)
            time.sleep(0.2)
        self.assertEqual(logs, ['cannot watch the keyboard: ConnectionResetError'])

    def test_watches_again_after_the_bus_connection_fails(self):
        # The bus may restart during an active session; the watch then resets
        # and forgets which keys were previously pressed, as their release
        # events are lost. The stand-in records the call before replying, so
        # the test awaits the outcome of the watch once the reply has been
        # delivered.
        handler, logs = Handler(), []
        self.watch(handler, logs.append)
        wait_for(lambda: handler.resets)
        self.assertEqual(handler.resets, 1)
        self.bus.terminate()
        self.bus.wait(5)
        self.start_bus()
        wait_for(lambda: handler.resets > 1, timeout=10)
        self.assertEqual(handler.resets, 2)
        wait_for(lambda: 'watching the keyboard again' in logs)
        self.a11y.key(False, 0, A, A, 38)
        wait_for(lambda: handler.keys)

    def test_the_daemon_as_niri_starts_it_moves_a_row_and_writes_no_key(self):
        # The entire sequence, including niri's environment: the substitute
        # transmits a typed letter via the bus, the row shifts, and no detail
        # regarding the key shows on stderr. When niri ceases to exist, the
        # daemon ends.
        path = os.path.join(self.tmp, 'niri.sock')
        niri = FakeNiri(path, OUTPUTS, ACTIVE, FOCUS)
        self.addCleanup(niri.close)
        env = dict(os.environ, NIRI_SOCKET=path, DBUS_SESSION_BUS_ADDRESS=self.address)
        daemon = subprocess.Popen([sys.executable, '-B', SCRIPT], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        self.addCleanup(daemon.wait, 5)
        self.addCleanup(daemon.kill)
        wait_for(lambda: self.a11y.calls and niri.stream_count)
        time.sleep(ro.SETTLE + 0.2)
        self.a11y.key(False, 0, A, A, 38)
        self.a11y.key(True, 0, A, A, 38)
        wait_for(lambda: niri.actions())
        self.assertEqual(niri.order(), [10, 12, 11, 13, 14, 15])
        niri.close()
        self.assertEqual(daemon.wait(5), 0)
        self.assertEqual(daemon.stderr.read(), '')
        self.assertEqual(daemon.stdout.read(), '')
        daemon.stdout.close()
        daemon.stderr.close()


class CommandTest(unittest.TestCase):
    def test_toggle_priority_from_the_command_line(self):
        # How the bind runs it: using niri's environment, refusing an
        # unnamed row with exit status 1 and a notification.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        niri = FakeNiri(path, OUTPUTS, ACTIVE, 103)
        self.addCleanup(niri.close)
        record = os.path.join(tmp.name, 'calls')
        script = os.path.join(tmp.name, 'notify-send')
        with open(script, 'w') as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {record}\n')
        os.chmod(script, 0o755)
        done = run('row-order.py', 'toggle-priority', NIRI_SOCKET=path, PATH=f'{tmp.name}:{os.environ.get("PATH", "")}')
        self.assertEqual(done.returncode, 1)
        with open(record) as f:
            self.assertIn('Priority unchanged', f.read())

    def test_without_niri_socket_neither_command_starts(self):
        # Run outside niri, there is no niri to communicate with.
        for args in ([], ['toggle-priority']):
            with self.subTest(args=args):
                done = run('row-order.py', *args, NIRI_SOCKET=None)
                self.assertEqual(done.returncode, 1)
                self.assertIn('NIRI_SOCKET is not set', done.stderr)

    def test_an_unknown_argument_is_refused(self):
        # A typo in a key binding must not start a second daemon.
        done = run('row-order.py', 'toggle')
        self.assertEqual(done.returncode, 2)
        self.assertIn('usage', done.stderr)


if __name__ == '__main__':
    unittest.main()
