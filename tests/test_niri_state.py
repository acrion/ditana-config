"""Tests for niri_state.py: python3 -B tests/test_niri_state.py

The events are built as niri sends them, every field as niri-ipc at a8562a1
writes it (niri-ipc/src/lib.rs), and their effect is the one niri-ipc's
EventStreamState gives them (niri-ipc/src/state.rs), apart from where the
windows stand on their rows, which State does not keep. The layout is one
that niri reported for a desk with two monitors and
empty-workspace-above-first.

impossibilities() and checking() here are the check of what niri can report,
which every state goes through before fed() hands it the next event;
CheckTest has its cases.
"""

import doctest
import functools
import json
import os
import random
import socket
import tempfile
import threading
import unittest
from unittest import mock

# Imported first: it keeps the tests away from the session of the user.
import niri_stand_in
import niri_state


def load_tests(loader, tests, ignore):
    tests.addTests(doctest.DocTestSuite(niri_state))
    return tests


# What niri reports, built field by field.

def ws(id, idx, output, active=False, focused=False, name=None, urgent=False, window=None):
    """One of niri's workspaces, every field as niri-ipc writes it."""
    return {'id': id, 'idx': idx, 'name': name, 'output': output, 'is_urgent': urgent, 'is_active': active,
            'is_focused': focused, 'active_window_id': window}


def position(column, tile=1):
    """A tiled window's layout as niri-ipc writes it, at column and tile (both counted from 1)."""
    return {'pos_in_scrolling_layout': [column, tile], 'tile_size': [1260.0, 2128.0], 'window_size': [1256, 2124],
            'tile_pos_in_workspace_view': None, 'window_offset_in_tile': [2.0, 2.0]}


def win(id, workspace, app='foot', title='', column=1, tile=1, floating=False, focused=False):
    """One of niri's windows, every field as niri-ipc writes it."""
    layout = dict(position(column, tile), pos_in_scrolling_layout=None) if floating else position(column, tile)
    return {'id': id, 'title': title, 'app_id': app, 'pid': 1000 + id, 'workspace_id': workspace,
            'is_focused': focused, 'is_floating': floating, 'is_urgent': False, 'layout': layout,
            'focus_timestamp': None}


def desk_rows():
    """The rows of the desk: on DP-1 an empty row at the top (44) and at the bottom (43) and windows on the
    others, 40 active and focused; on HDMI-A-1 windows on 5 only, between its empty rows."""
    return [ws(44, 1, 'DP-1'), ws(41, 2, 'DP-1', window=170), ws(40, 3, 'DP-1', active=True, focused=True, window=172),
            ws(38, 4, 'DP-1', window=167), ws(2, 5, 'DP-1', window=125), ws(4, 6, 'DP-1', window=3),
            ws(35, 7, 'DP-1', window=169), ws(43, 8, 'DP-1'),
            ws(39, 1, 'HDMI-A-1'), ws(5, 2, 'HDMI-A-1', active=True, window=4), ws(36, 3, 'HDMI-A-1')]


def desk_windows():
    """The windows of the desk; brave (172), the active window of the focused row, has the focus."""
    return [win(170, 41, 'brave-browser'), win(172, 40, 'brave-browser', 'Ditana – GitHub', focused=True),
            win(173, 40, 'footclient', '~/src', column=2), win(167, 38, 'brave-browser'),
            win(125, 2, 'brave-browser'), win(3, 4, 'footclient'), win(169, 35, 'signal'),
            win(4, 5, 'brave-browser', 'YouTube')]


def burst(rows=None, windows=None):
    """What niri sends first on a new event stream (EventStreamState::replicate), for rows and windows."""
    return [{'WorkspacesChanged': {'workspaces': desk_rows() if rows is None else rows}},
            {'WindowsChanged': {'windows': desk_windows() if windows is None else windows}},
            {'KeyboardLayoutsChanged': {'keyboard_layouts': {'names': ['custom'], 'current_idx': 0}}},
            {'OverviewOpenedOrClosed': {'is_open': False}},
            {'ConfigLoaded': {'failed': False}},
            {'CastsChanged': {'casts': []}},
            {'TouchpadToggled': {'on': True}}]


def fed(*events, state=None):
    """state (a new State unless given) after events, each checked first as checking() does."""
    state = niri_state.State() if state is None else state
    apply = checking(niri_state.State.apply)
    for event in events:
        apply(state, event)
    return state


def desk(rows=None, windows=None):
    """A State after niri's burst for the rows and windows of the desk, or for rows and windows if given."""
    return fed(*burst(rows, windows))


def renumbered(rows):
    """rows, one output's or several, with each output's indices counted from 1 again in the order given."""
    seen = {}
    out = []
    for w in rows:
        seen[w['output']] = seen.get(w['output'], 0) + 1
        out.append(dict(w, idx=seen[w['output']]))
    return out


def snapshot(state):
    """Everything state holds, to compare before and after an event."""
    return json.dumps([state.workspaces, state.windows, sorted(state.seen)], sort_keys=True)


# The check of what niri is capable of reporting.

WORKSPACE_EVENTS = frozenset({'WorkspacesChanged', 'WorkspaceActivated', 'WorkspaceUrgencyChanged',
                              'WorkspaceActiveWindowChanged'})


def impossibilities(state, vanished=frozenset()):
    """What in state niri would never report, one finding each; an empty list for a state niri can report.

    On every output niri keeps rows numbered from 1 without a gap, exactly
    one of them active, and below the others an empty row without a name;
    while it has no monitor at all it keeps all rows on no output, numbered
    the same way, none of them active. While there is an output, exactly one row
    is focused, the active row of the focused output; without one, none is.
    Every window is on a row the state lists, on none while it is dragged,
    or on one of vanished, rows that a WorkspacesChanged has just removed:
    niri reports the windows after the rows, so a window of a removed row
    points at it until the event that closes or moves it (see checking()).
    """
    workspaces, problems = state.workspaces, []
    for w in state.windows.values():
        row = w['workspace_id']
        if row is not None and row not in workspaces and row not in vanished:
            problems.append(f'window {w["id"]} is on workspace {row}, which the state lacks')
    holding = state.occupied()
    outputs = {}
    for w in workspaces.values():
        outputs.setdefault(w['output'], []).append(w)
    for output, rows in outputs.items():
        rows.sort(key=lambda w: w['idx'])
        if [w['idx'] for w in rows] != list(range(1, len(rows) + 1)):
            problems.append(f'{output} has the indices {[w["idx"] for w in rows]}')
        active = [w['id'] for w in rows if w['is_active']]
        if output is None:
            if active:
                problems.append(f'the workspaces {active} are active on no output')
            continue
        if len(active) != 1:
            problems.append(f'{output} has the active workspaces {active}')
        if rows[-1]['id'] in holding or rows[-1]['name'] is not None:
            problems.append(f'{output} lacks an empty workspace at the bottom')
    focused = [w['id'] for w in workspaces.values() if w['is_focused']]
    if any(output is not None for output in outputs):
        if not focused:
            problems.append('no workspace is focused')
        elif len(focused) > 1:
            problems.append(f'the workspaces {focused} are all focused')
    elif focused:
        problems.append(f'the workspaces {focused} are focused on no output')
    problems += [f'workspace {i} is focused but not active' for i in focused if not workspaces[i]['is_active']]
    return problems


def check(state):
    """Raises AssertionError if state is one niri never reports (see impossibilities())."""
    problems = impossibilities(state, getattr(state, 'vanished', frozenset()))
    if problems:
        raise AssertionError('a state niri never reports: ' + '; '.join(problems))


def checking(apply):
    """apply, State.apply, checking the state it is handed first.

    Every event about the rows begins a new refresh of niri's, or is the
    WorkspacesChanged that a refresh starts with, so it notes on the state
    as vanished the rows that it removes and forgets the rows noted before:
    by then niri has reported the windows of those.
    """
    @functools.wraps(apply)
    def check_first(state, event, *args, **kwargs):
        check(state)
        before = set(state.workspaces)
        try:
            return apply(state, event, *args, **kwargs)
        finally:
            if niri_state.kind_of(event) in WORKSPACE_EVENTS:
                state.vanished = before - set(state.workspaces)
    return check_first


class EventTest(unittest.TestCase):
    """Each event niri-ipc's EventStreamState applies, with the effect it gives it there, apart from WindowLayoutsChanged."""

    def test_the_burst_makes_the_state_ready_once_rows_and_windows_are_in(self):
        # niri sends the rows first and the windows immediately
        # thereafter; without the windows, each row would look empty.
        state = niri_state.State()
        self.assertEqual(state.missing(), ['WorkspacesChanged', 'WindowsChanged'])
        fed(*burst()[:1], state=state)
        self.assertEqual((state.ready(), state.missing()), (False, ['WindowsChanged']))
        fed(*burst()[1:], state=state)
        self.assertEqual((state.ready(), state.missing()), (True, []))

    def test_workspaces_changed_replaces_every_row(self):
        # HDMI-A-1 is unplugged: niri moves the row containing windows (5)
        # to DP-1, positioning it ahead of the empty row at the bottom, and
        # drops the empty ones (into_workspaces and append_workspaces in
        # src/layout/monitor.rs). It sends every row again, and the rows it
        # omits are no longer present.
        dp1 = [w for w in desk_rows() if w['output'] == 'DP-1']
        moved = dict(next(w for w in desk_rows() if w['id'] == 5), output='DP-1', is_active=False)
        state = fed({'WorkspacesChanged': {'workspaces': renumbered(dp1[:-1] + [moved] + dp1[-1:])}}, state=desk())
        self.assertEqual([w['id'] for w in state.rows('DP-1')], [44, 41, 40, 38, 2, 4, 35, 5, 43])
        self.assertEqual(state.rows('HDMI-A-1'), [])
        check(state)

    def test_activating_a_row_without_the_focus_changes_only_its_output(self):
        # A row becomes active on HDMI-A-1 while DP-1 maintains focus, as
        # the *-under-mouse actions establish this, which the mouse wheel
        # runs within the overview.
        state = fed({'WorkspaceActivated': {'id': 36, 'focused': False}}, state=desk())
        self.assertEqual([i for i, w in state.workspaces.items() if w['is_active']], [40, 36])
        self.assertEqual([i for i, w in state.workspaces.items() if w['is_focused']], [40])

    def test_activating_a_row_with_the_focus_moves_the_focus_across_outputs(self):
        # Mod+Shift+Left to HDMI-A-1: the active row of that output
        # acquires focus, while DP-1 keeps its current active row.
        state = fed({'WorkspaceActivated': {'id': 5, 'focused': True}}, state=desk())
        self.assertEqual([i for i, w in state.workspaces.items() if w['is_active']], [40, 5])
        self.assertEqual([i for i, w in state.workspaces.items() if w['is_focused']], [5])

    def test_urgency_and_active_window_change_one_row(self):
        state = fed({'WorkspaceUrgencyChanged': {'id': 35, 'urgent': True}},
                    {'WorkspaceActiveWindowChanged': {'workspace_id': 40, 'active_window_id': 173}}, state=desk())
        self.assertEqual([i for i, w in state.workspaces.items() if w['is_urgent']], [35])
        self.assertEqual(state.workspaces[40]['active_window_id'], 173)

    def test_windows_changed_replaces_every_window(self):
        # niri sends the whole list of windows exclusively within the burst
        # that starts a stream, and each script here applies that burst to
        # a new State. State, much like niri-ipc's EventStreamState,
        # applies it to a State that already maintains windows as well:
        # given the burst of a stream niri started after foot (173) closed,
        # the State of the prior stream retains only the windows from the
        # new one.
        windows = [w for w in desk_windows() if w['id'] != 173]
        state = fed(*burst(windows=windows), state=desk())
        self.assertEqual(sorted(state.windows), sorted(w['id'] for w in windows))
        check(state)

    def test_a_window_that_opens_with_the_focus_takes_it_from_the_others(self):
        # kitty is launched adjacent to the window currently in focus,
        # brave, in row 40, and niri does not emit a WindowFocusChanged
        # event for a window that opens while already focused.
        state = desk()
        fed({'WindowOpenedOrChanged': {'window': win(181, 40, 'kitty', column=2, focused=True)}},
            {'WindowLayoutsChanged': {'changes': [[173, position(3)]]}}, state=state)
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [181])

    def test_a_window_that_changes_without_the_focus_leaves_the_focus(self):
        # A terminal located behind the window currently in focus updates its
        # title.
        state = fed({'WindowOpenedOrChanged': {'window': win(173, 40, 'footclient', 'make', column=2)}},
                    state=desk())
        self.assertEqual(state.windows[173]['title'], 'make')
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [172])

    def test_a_closed_window_is_gone(self):
        state = fed({'WindowClosed': {'id': 173}}, state=desk())
        self.assertNotIn(173, state.windows)

    def test_the_focus_moves_to_one_window_or_to_none(self):
        # rofi, the lock screen, or the overview take the keyboard
        # from every window.
        state = fed({'WindowFocusChanged': {'id': 173}}, state=desk())
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [173])
        fed({'WindowFocusChanged': {'id': None}}, state=state)
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [])

    def test_focus_timestamp_and_urgency_change_one_window(self):
        state = fed({'WindowFocusTimestampChanged': {'id': 173, 'focus_timestamp': {'secs': 5, 'nanos': 7}}},
                    {'WindowUrgencyChanged': {'id': 169, 'urgent': True}}, state=desk())
        self.assertEqual(state.windows[173]['focus_timestamp'], {'secs': 5, 'nanos': 7})
        self.assertEqual([i for i, w in state.windows.items() if w['is_urgent']], [169])

    def test_where_a_window_stands_on_its_row_is_not_kept(self):
        # Mod+Ctrl+Left on foot (173): niri sends no WindowOpenedOrChanged
        # event for a window that merely relocates (src/ipc/server.rs), only
        # a single WindowLayoutsChanged event encompassing the new columns
        # of both windows. No helper asks where a window stands, so State
        # keeps no layout, not even the one a window came with, which only
        # such an event would keep up to date.
        state = fed({'WindowFocusChanged': {'id': 173}}, state=desk())
        self.assertEqual([i for i, w in state.windows.items() if 'layout' in w], [])
        before = snapshot(state)
        moved = {'WindowLayoutsChanged': {'changes': [[172, position(2)], [173, position(1)]]}}
        self.assertFalse(state.apply(moved))
        self.assertEqual(snapshot(state), before)

    def test_events_it_does_not_know_and_ids_it_does_not_hold_change_nothing(self):
        # niri introduces events progressively, and the rest of what it
        # sends, such as the keyboard layouts, is about neither rows nor
        # windows. An identifier that the state does not hold, which niri-ipc
        # interprets as a flaw, arises solely when a list could not be read.
        state = desk()
        before = snapshot(state)
        for event in (*burst()[2:], {'ScreenshotCaptured': {'path': None}}, {'WindowShaded': {'id': 172}},
                      {'WorkspaceActivated': {'id': 999, 'focused': True}}, {'WindowClosed': {'id': 999}},
                      {'WorkspaceActiveWindowChanged': {'workspace_id': 999, 'active_window_id': 1}},
                      {'WindowLayoutsChanged': {'changes': [[999, position(1)]]}}, {'CastStopped': {'stream_id': 3}},
                      ['not', 'an', 'event'], {'Two': 1, 'Keys': 2}, 'WindowClosed', None):
            with self.subTest(event=event):
                self.assertEqual(state.apply(event), niri_state.kind_of(event) in niri_state.KNOWN)
                self.assertEqual(snapshot(state), before)


class TransientTest(unittest.TestCase):
    """The states niri's stream passes through within one refresh, which are not consistent."""

    def test_a_window_can_point_at_a_row_that_niri_has_just_removed(self):
        # signal (169) closes on row 35, which is neither active nor the
        # final one, so niri immediately removes the row and reports the
        # rows first, the window after them (src/layout/mod.rs,
        # remove_window; src/ipc/server.rs).
        state = desk()
        rows = renumbered([w for w in desk_rows() if w['id'] != 35])
        fed({'WorkspacesChanged': {'workspaces': rows}}, state=state)
        self.assertEqual(state.windows[169]['workspace_id'], 35)
        self.assertEqual((35 in state.occupied(), state.vanished), (True, {35}))
        fed({'WindowClosed': {'id': 169}}, state=state)
        self.assertNotIn(169, state.windows)

    def test_the_focused_row_changes_before_the_focused_window(self):
        # Mod+Page_Down: niri reports the row first and the window subsequently.
        state = fed({'WorkspaceActivated': {'id': 38, 'focused': True}}, state=desk())
        self.assertEqual(([i for i, w in state.workspaces.items() if w['is_focused']],
                          [i for i, w in state.windows.items() if w['is_focused']]), ([38], [172]))
        fed({'WindowFocusChanged': {'id': 167}}, state=state)
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [167])


class UnreadableTest(unittest.TestCase):
    """Events a niri-git could send otherwise: a field dropped, renamed or of another type."""

    def test_rows_that_cannot_be_read_leave_no_rows_until_readable_ones_come(self):
        # A row lacking its id, index, name, or output cannot be placed.
        # The rows known previously are still gone regardless, and the
        # state is not ready until niri sends rows that can be read: a
        # niri-git that retyped the name, an Option, only where it is set
        # sends such rows again once no row bears a name.
        for label, change, error in (('no id', lambda w: w.pop('id'), KeyError),
                                     ('no index', lambda w: w.pop('idx'), KeyError),
                                     ('no name', lambda w: w.pop('name'), KeyError),
                                     ('no output', lambda w: w.pop('output'), KeyError),
                                     ('id as a string', lambda w: w.update(id=str(w['id'])), TypeError),
                                     ('index as a string', lambda w: w.update(idx=str(w['idx'])), TypeError),
                                     ('name as an object', lambda w: w.update(name={'text': w['name']}), TypeError),
                                     ('output as an object', lambda w: w.update(output={'name': w['output']}),
                                      TypeError)):
            with self.subTest(label):
                state = desk()
                rows = desk_rows()
                for w in rows:
                    change(w)
                with self.assertRaises(error):
                    state.apply({'WorkspacesChanged': {'workspaces': rows}})
                self.assertEqual((state.workspaces, state.ready()), ({}, False))
                self.assertEqual(len(state.windows), 8)
                state.apply({'WorkspacesChanged': {'workspaces': desk_rows()}})
                self.assertTrue(state.ready())

    def leaves_no_list(self, kind, body):
        """Asserts that the list event kind with body cannot be read and leaves its list empty and not received.

        niri sends WindowsChanged only in the burst of a new stream, and one
        niri writes a body in one shape only, so a list of windows it cannot
        read comes at the start of a stream, where each helper begins with a
        State of its own. State reads each event on its own, though, as
        niri-ipc's EventStreamState does, and what it is left with here is
        what a new stream from that niri gives: that list empty, the other
        one as niri sent it.
        """
        state = desk()
        with self.assertRaises(TypeError):
            state.apply({kind: body})
        self.assertEqual((getattr(state, niri_state.LISTS[kind]), state.missing()), ({}, [kind]))

    def test_a_list_that_is_no_list_is_no_list_of_rows_or_windows(self):
        # A niri-git that writes the list as an object by id, omits it,
        # or writes its items in a different way.
        for kind, field in niri_state.LISTS.items():
            for value in ({}, None, 'rows', [None], [[1, 2]]):
                with self.subTest(kind=kind, value=value):
                    self.leaves_no_list(kind, {field: value})

    def test_a_list_event_whose_body_is_no_object_is_no_list_either(self):
        # A niri-git that turns the event into a newtype variant, which
        # serde writes as its value alone: the list itself, or null when an
        # Option is unset. That list is as unreadable as one whose field
        # cannot be read, and the list preceding it must not stay either.
        for kind, items in (('WorkspacesChanged', desk_rows()), ('WindowsChanged', desk_windows())):
            for body in (items, [], None):
                with self.subTest(kind=kind, body=body):
                    self.leaves_no_list(kind, body)

    def test_windows_that_cannot_be_told_apart_leave_no_windows(self):
        # Without its identifier, a window cannot be found again; niri
        # sends the whole list of windows only on a new stream.
        for change, error in ((lambda w: w.pop('id'), KeyError), (lambda w: w.update(id=str(w['id'])), TypeError)):
            state = desk()
            windows = desk_windows()
            change(windows[0])
            with self.assertRaises(error):
                state.apply({'WindowsChanged': {'windows': windows}})
            self.assertEqual((state.windows, state.ready()), ({}, False))

    def test_an_event_it_cannot_read_changes_nothing(self):
        # Each event concerning a single row or window lacking the field
        # specifying which one, or possessing it of a different type.
        # The state remains unchanged, and ready.
        for event, error in (({'WorkspaceActivated': {'focused': True}}, KeyError),
                             ({'WorkspaceActivated': {'id': '40', 'focused': True}}, TypeError),
                             ({'WorkspaceUrgencyChanged': {'urgent': True}}, KeyError),
                             ({'WorkspaceActiveWindowChanged': {'id': 40, 'active_window_id': 173}}, KeyError),
                             ({'WindowOpenedOrChanged': {'win': win(181, 40)}}, KeyError),
                             ({'WindowOpenedOrChanged': {'window': dict(win(181, 40), id=None)}}, TypeError),
                             ({'WindowOpenedOrChanged': {'window': [181, 40]}}, TypeError),
                             ({'WindowClosed': {'window_id': 172}}, KeyError),
                             ({'WindowClosed': {'id': [172]}}, TypeError),
                             ({'WindowUrgencyChanged': {'id': 1.5, 'urgent': True}}, TypeError),
                             ({'WindowFocusTimestampChanged': {'focus_timestamp': None}}, KeyError),
                             ({'WindowClosed': 172}, TypeError)):
            with self.subTest(event=event):
                state = desk()
                before = snapshot(state)
                with self.assertRaises(error):
                    state.apply(event)
                self.assertEqual(snapshot(state), before)
                self.assertTrue(state.ready())

    def test_a_flag_of_another_type_reads_as_false(self):
        # A missing flag is interpreted as false, and so is any flag that
        # a niri-git sends as a string or an object: "false" interpreted
        # as truth would credit the keys to a window that altered only
        # its title.
        for value in ('true', 'false', {'value': True}, 1, None):
            with self.subTest(value=value):
                state = desk()
                fed({'WindowOpenedOrChanged': {'window': dict(win(173, 40, 'footclient', 'make', column=2),
                                                              is_focused=value)}},
                    {'WorkspaceActivated': {'id': 38, 'focused': value}}, state=state)
                self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [172])
                self.assertEqual([i for i, w in state.workspaces.items() if w['is_focused']], [40])
                rows = [dict(w, is_active=value, is_focused=value, is_urgent=value) for w in desk_rows()]
                state.apply({'WorkspacesChanged': {'workspaces': rows}})
                self.assertFalse(any(w[f] for w in state.workspaces.values()
                                     for f in ('is_active', 'is_focused', 'is_urgent')))

    def test_a_link_or_a_label_of_another_type_reads_as_unset(self):
        # A window for which the row cannot be determined contributes to
        # no row, as while it is being dragged; a title or app id that
        # cannot be read appears as none, and likewise a focus that refers
        # to no window.
        windows = [dict(w, workspace_id={'Id': w['workspace_id']}, title=7, app_id=['brave'])
                   for w in desk_windows()]
        state = desk(windows=windows)
        self.assertTrue(state.ready())
        self.assertEqual(state.occupied(), set())
        self.assertEqual({(w['title'], w['app_id']) for w in state.windows.values()}, {(None, None)})
        state.apply({'WindowFocusChanged': {'id': '173'}})
        self.assertEqual([i for i, w in state.windows.items() if w['is_focused']], [])

    def test_garbled_events_raise_nothing_but_key_and_type_errors(self):
        # Whatever a niri-git sends, a helper constructed upon this must
        # be capable of catching it: every event from niri, with fields
        # dropped, renamed, or retyped at any level of nesting, repeated
        # several thousand times. The loop establishes that only KeyError
        # or TypeError escapes apply(), and that the readers of the state
        # work on whatever remains. It does not establish that a value of
        # another type is caught; that is left to tests of the checks
        # themselves, such as those for the flags of the rows.
        corpus = burst() + [{'WorkspaceActivated': {'id': 38, 'focused': True}},
                            {'WorkspaceUrgencyChanged': {'id': 35, 'urgent': True}},
                            {'WorkspaceActiveWindowChanged': {'workspace_id': 40, 'active_window_id': 173}},
                            {'WindowOpenedOrChanged': {'window': win(181, 40, 'kitty', column=2, focused=True)}},
                            {'WindowClosed': {'id': 173}}, {'WindowFocusChanged': {'id': 167}},
                            {'WindowFocusTimestampChanged': {'id': 173, 'focus_timestamp': {'secs': 5, 'nanos': 7}}},
                            {'WindowUrgencyChanged': {'id': 169, 'urgent': True}},
                            {'WindowLayoutsChanged': {'changes': [[172, position(2)], [173, position(1)]]}}]
        others = [None, True, False, 0, -1, 2 ** 70, 1.5, '', 'x', [], [1], [[1, {}]], {}, {'a': 1}]
        rng = random.Random(20261116)

        def garble(value):
            if isinstance(value, dict) and value and rng.random() < 0.7:
                key = rng.choice(list(value))
                choice = rng.random()
                if choice < 0.3:
                    return {k: v for k, v in value.items() if k != key}
                if choice < 0.45:
                    return {(k + '_' if k == key else k): v for k, v in value.items()}
                return dict(value, **{key: garble(value[key])})
            if isinstance(value, list) and value and rng.random() < 0.7:
                at = rng.randrange(len(value))
                return value[:at] + [garble(value[at])] + value[at + 1:]
            return rng.choice(others)

        for _ in range(3000):
            state = desk()
            event = rng.choice(corpus)
            garbled = {next(iter(event)): garble(next(iter(event.values())))}
            try:
                state.apply(garbled)
            except niri_state.UNREADABLE:
                pass
            state.occupied(), state.missing()
            for output in ('DP-1', 'HDMI-A-1', None):
                niri_state.top_row(state.rows(output), state.occupied())

    def test_what_is_logged_is_the_kind_of_event_and_of_error_only(self):
        # An event may contain a window's title, and the text of an error
        # may contain part of the event.
        event = {'WindowOpenedOrChanged': {'window': {'title': 'Bank statement', 'workspace_id': 40}}}
        with self.assertRaises(KeyError) as caught:
            niri_state.State().apply(event)
        self.assertEqual(niri_state.unreadable(event, caught.exception),
                         'cannot read a WindowOpenedOrChanged event: KeyError')


class TopRowTest(unittest.TestCase):
    """Whether the first row of an output is the empty one that nothing moves above."""

    def top(self, state, output='DP-1'):
        return niri_state.top_row(state.rows(output), state.occupied())

    def test_each_output_goes_by_its_own_first_row(self):
        # A layout block within the output section of HDMI-A-1 disables
        # empty-workspace-above-first for that output alone: its first row
        # holds windows, whereas DP-1 continues to have an empty one.
        state = desk(renumbered([w for w in desk_rows() if w['id'] != 39]))
        self.assertEqual((self.top(state), self.top(state, 'HDMI-A-1')), (1, 0))

    def test_a_named_empty_first_row_is_one_like_the_others(self):
        # A row named while vacant is kept for something; the name can even
        # hold the marker.
        rows = renumbered([dict(w, name='later') if w['id'] == 41 else w for w in desk_rows()
                           if w['id'] not in (44, 39)])
        windows = [w for w in desk_windows() if w['workspace_id'] != 41]
        self.assertEqual(self.top(desk(rows, windows)), 0)

    def test_the_first_row_counts_as_the_top_row_once_its_last_window_has_closed(self):
        # Without empty-workspace-above-first, niri keeps the row while the
        # user stays on it, and whatever moves meanwhile leaves it there.
        rows = renumbered([w for w in desk_rows() if w['output'] == 'HDMI-A-1' and w['id'] != 39]
                          + [dict(w, is_active=w['id'] == 41, is_focused=w['id'] == 41)
                             for w in desk_rows() if w['output'] == 'DP-1' and w['id'] != 44])
        state = desk(rows)
        self.assertEqual(self.top(state), 0)
        fed({'WindowClosed': {'id': 170}}, state=state)
        self.assertEqual(self.top(state), 1)

    def test_a_lone_row_is_no_top_row(self):
        # After niri has tidied an output lacking windows, it maintains a
        # single row there, serving simultaneously as both the top and
        # bottom row.
        rows = [w for w in desk_rows() if w['output'] == 'DP-1'] + [ws(39, 1, 'HDMI-A-1', active=True)]
        windows = [w for w in desk_windows() if w['workspace_id'] != 5]
        self.assertEqual(self.top(desk(rows, windows), 'HDMI-A-1'), 0)


class FakeNiri:
    """A stand-in for niri's socket: one reply line per request, and after the reply to "EventStream" the
    events of the next entry in sessions; replies maps requests to their replies."""

    def __init__(self, path, sessions=(), replies=None):
        self.path, self.sessions = path, list(sessions)
        self.replies = {'Version': {'Ok': {'Version': 'stand-in'}}, 'EventStream': {'Ok': 'Handled'},
                        **(replies or {})}
        self.requests = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn:
                for line in conn.makefile('rb'):
                    request = json.loads(line)
                    self.requests.append(request)
                    reply = (self.replies.get(request) if isinstance(request, str) else None) or {'Err': 'unknown'}
                    conn.sendall(json.dumps(reply).encode() + b'\n')
                    if request == 'EventStream':
                        if 'Ok' in reply and self.sessions:
                            conn.sendall(b''.join(json.dumps(e).encode() + b'\n' if not isinstance(e, bytes)
                                                  else e for e in self.sessions.pop(0)))
                        break

    def close(self):
        """Ends the stand-in; the thread that accepts connections ends before the socket closes, as in niri_stand_in.FakeNiri.close()."""
        try:
            self.server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.thread.join(5)
        self.server.close()
        if os.path.exists(self.path):
            os.unlink(self.path)


class StreamTest(unittest.TestCase):
    """Reading niri's event stream, against a stand-in for niri's socket."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'niri.sock')

    def niri(self, sessions=(), **options):
        fake = FakeNiri(self.path, sessions, **options)
        self.addCleanup(fake.close)
        return fake

    def test_a_closed_stand_in_accepts_nothing_more(self):
        # A thread still on its way into accept() when the socket closed
        # could take the connections of the next test, whose socket gets the
        # same descriptor, and answer them; under load, that next test failed.
        fake = self.niri()
        fake.close()
        self.assertFalse(fake.thread.is_alive())

    def test_a_line_that_is_no_json_is_skipped(self):
        # An event that a more recent niri writes otherwise must not end the
        # stream.
        self.niri([[burst()[0], b'{"WindowsChanged": \n', burst()[1]]])
        with niri_state.stream(self.path) as events:
            self.assertEqual([niri_state.kind_of(e) for e in events], ['WorkspacesChanged', 'WindowsChanged'])

    def test_a_refusal_is_a_connection_error_that_says_what_niri_answered(self):
        self.niri([[]], replies={'EventStream': {'Err': 'unknown request'}})
        with self.assertRaisesRegex(ConnectionError, 'unknown request'):
            with niri_state.stream(self.path):
                pass

    def test_follow_connects_again_after_each_stream_and_returns_once_niri_is_gone(self):
        # niri ends the stream of a reader that falls behind; what the
        # reader had knowledge of might then be outdated, and it resumes
        # fresh from the burst.
        niri = self.niri([burst()[:1], burst()[:2]])
        self.addCleanup(setattr, niri_state, 'RECONNECT', niri_state.RECONNECT)
        niri_state.RECONNECT = 0.05
        received, ends = [], []

        def ended():
            ends.append(len(received))
            if len(ends) == 2:
                niri.close()
        niri_state.follow(self.path, received.append, ended=ended)
        self.assertEqual([niri_state.kind_of(e) for e in received],
                         ['WorkspacesChanged', 'WorkspacesChanged', 'WindowsChanged'])
        self.assertEqual(ends, [1, 3])

    def test_request_ask_and_alive(self):
        self.niri()
        self.assertEqual(niri_state.request(self.path, 'Version'), {'Ok': {'Version': 'stand-in'}})
        self.assertEqual(niri_state.ask(self.path, 'Version'), {'Version': 'stand-in'})
        with self.assertRaisesRegex(ConnectionError, 'Casts.*unknown'):
            niri_state.ask(self.path, 'Casts')
        self.assertTrue(niri_state.alive(self.path))
        self.assertFalse(niri_state.alive(self.path + '.gone'))

    def test_current_holds_what_niri_answers_now(self):
        niri = self.niri(replies={'Workspaces': {'Ok': {'Workspaces': desk_rows()}},
                                  'Windows': {'Ok': {'Windows': desk_windows()}}})
        self.assertEqual(snapshot(niri_state.current(self.path)), snapshot(desk()))
        # A list that cannot be read must not pass for a niri without
        # windows: move-column.py would take every row for an empty one.
        niri.replies['Windows'] = {'Ok': {'Windows': None}}
        with self.assertRaises(TypeError):
            niri_state.current(self.path)


class LockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.path = os.path.join(tmp.name, 'niri.wayland-1.3006.sock')
        self.other = os.path.join(tmp.name, 'niri.wayland-1.4242.sock')

    def test_a_helper_for_another_niri_takes_a_lock_of_its_own(self):
        # A different instance of niri possesses a socket of its own, named
        # using its process ID, and maintains its own instance of each
        # helper; no lock is shared between the two helpers either. The
        # locks lie beside the socket, where nobody but the user can put
        # anything in their place.
        first = niri_state.instance_lock('row-order', self.path)
        self.assertIsNotNone(first)
        self.addCleanup(first.close)
        self.assertIsNone(niri_state.instance_lock('row-order', self.path))
        for name, path in (('row-order', self.other), ('named-workspaces', self.path)):
            other = niri_state.instance_lock(name, path)
            self.assertIsNotNone(other)
            other.close()
        self.assertEqual(sorted(os.listdir(self.tmp)), ['named-workspaces.niri.wayland-1.3006.sock.lock',
                                                        'row-order.niri.wayland-1.3006.sock.lock',
                                                        'row-order.niri.wayland-1.4242.sock.lock'])

    def test_each_helper_takes_the_lock_under_its_own_name(self):
        # niri starts both helpers (spawn-at-startup in
        # workspace-sorting.kdl). Under a single name, whichever begins
        # second would find the lock already held and terminate silently.
        # The stand-in for the lock exits main() at the point where it would
        # take the lock, ensuring neither helper proceeds to follow niri or
        # monitor the keyboard.
        class Held(Exception):
            pass
        taken = []

        def lock(name, path):
            taken.append((name, path))
            raise Held
        for name, args in (('row-order', ([],)), ('named-workspaces', ())):
            with self.subTest(helper=name):
                module = niri_stand_in.load(name + '.py')
                taken.clear()
                with mock.patch.object(niri_state, 'instance_lock', lock), \
                        mock.patch.dict(os.environ, {'NIRI_SOCKET': self.path}):
                    with self.assertRaises(Held):
                        module.main(*args)
                self.assertEqual(taken, [(name, self.path)])

    def test_only_one_helper_at_a_time_holds_the_lock_for_moves(self):
        # The second one gets it as soon as the first one lets go, or gives
        # up after the time it is given. Another niri has a lock of its own.
        held = niri_state.take_lock(self.path)
        self.assertIsNone(niri_state.take_lock(self.path, 0.05))
        other = niri_state.take_lock(self.other, 0)
        self.assertIsNotNone(other)
        os.close(other)
        timer = threading.Timer(0.1, os.close, [held])
        timer.start()
        second = niri_state.take_lock(self.path)
        timer.join()
        self.assertIsNotNone(second)
        os.close(second)


class DeclaredTest(unittest.TestCase):
    """The note of the workspaces declared in config.kdl, which named-workspaces.py writes and move-column.py reads."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.path = os.path.join(tmp.name, 'niri.wayland-1.3006.sock')
        self.other = os.path.join(tmp.name, 'niri.wayland-1.4242.sock')

    def test_the_note_lies_beside_the_socket_of_its_niri(self):
        # Another niri instance has a socket of its own, and workspaces of
        # its own under the same ids. A later note takes the place of the
        # one before, an empty one included, and the file that
        # write_declared() writes it into first does not stay behind.
        niri_state.write_declared(self.path, {13, 11})
        self.assertEqual(niri_state.read_declared(self.path), {11, 13})
        self.assertEqual(niri_state.read_declared(self.other), frozenset())
        niri_state.write_declared(self.path, set())
        self.assertEqual(niri_state.read_declared(self.path), frozenset())
        self.assertEqual(os.listdir(self.tmp), ['declared-workspaces.niri.wayland-1.3006.sock.json'])

    def test_a_note_that_is_no_list_of_ids_declares_nothing(self):
        # Only write_declared() writes the note, a whole one at a time, so
        # anything else there is none of its notes. It names no workspace
        # rather than a wrong one, and raises nothing that would stop a
        # move by key.
        for text in (b'', b'[11, 1', b'{"11": true}', b'[11, "13"]', b'[true]', b'[11.0]', b'\xff[11]'):
            with self.subTest(text=text):
                with open(niri_state.declared_path(self.path), 'wb') as f:
                    f.write(text)
                self.assertEqual(niri_state.read_declared(self.path), frozenset())


class CheckTest(unittest.TestCase):
    """impossibilities(), which every state that fed() builds goes through. Each case is a state niri never
    reports, built the way a test once built one or easily could, or one it does report that the check must
    let through."""

    def problems(self, state):
        return impossibilities(state, getattr(state, 'vanished', frozenset()))

    def test_the_rows_of_the_desk_are_possible(self):
        self.assertEqual(self.problems(desk()), [])

    def test_a_window_on_a_workspace_the_state_never_had(self):
        # Three tests previously maintained DP-1's rows exclusively, yet every
        # window.
        rows = [w for w in desk_rows() if w['output'] == 'DP-1']
        self.assertEqual(self.problems(self.raw(rows, desk_windows())),
                         ['window 4 is on workspace 5, which the state lacks'])

    def raw(self, rows, windows):
        """A State fed rows and windows without the check, for the cases that build a state niri never reports."""
        state = niri_state.State()
        state.apply({'WorkspacesChanged': {'workspaces': rows}})
        state.apply({'WindowsChanged': {'windows': windows}})
        return state

    def test_a_window_being_dragged_is_on_no_workspace(self):
        # niri reports a window it is dragging as belonging to no workspace.
        windows = [dict(w, workspace_id=None) if w['id'] == 173 else w for w in desk_windows()]
        self.assertEqual(self.problems(self.raw(desk_rows(), windows)), [])

    def test_a_window_on_a_row_a_workspaces_changed_has_just_removed_is_possible(self):
        # See TransientTest; once a subsequent event concerning the rows
        # has come, the window must have disappeared.
        state = desk()
        fed({'WorkspacesChanged': {'workspaces': renumbered([w for w in desk_rows() if w['id'] != 35])}},
            state=state)
        self.assertEqual(self.problems(state), [])
        with self.assertRaisesRegex(AssertionError, 'window 169 is on workspace 35'):
            fed({'WorkspaceActivated': {'id': 38, 'focused': True}},
                {'WorkspaceActivated': {'id': 2, 'focused': True}}, state=state)

    def test_indices_that_do_not_start_at_1_or_have_a_gap(self):
        # The empty top row left out without shifting the remaining rows
        # upward, and a row removed from the middle in the same way.
        rows = desk_rows()
        self.assertEqual(self.problems(self.raw(rows[1:], desk_windows())),
                         ['DP-1 has the indices [2, 3, 4, 5, 6, 7, 8]'])
        windows = [w for w in desk_windows() if w['workspace_id'] != 38]
        self.assertEqual(self.problems(self.raw([w for w in rows if w['id'] != 38], windows)),
                         ['DP-1 has the indices [1, 2, 3, 5, 6, 7, 8]'])

    def test_an_output_with_two_active_rows_or_none(self):
        # A row manually activated without taking the active row's
        # position, or conversely.
        rows = [dict(w, is_active=True) if w['id'] == 43 else w for w in desk_rows()]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())), ['DP-1 has the active workspaces [40, 43]'])
        rows = [dict(w, is_active=False) if w['id'] == 5 else w for w in desk_rows()]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())), ['HDMI-A-1 has the active workspaces []'])

    def test_a_focused_row_that_is_not_active_or_no_focused_row(self):
        # Four tests previously shifted the active row manually and left
        # the focus behind, and one could similarly relocate the focus
        # away with it; niri shifts both simultaneously, and while it
        # has an output, one row maintains the focus.
        rows = [dict(w, is_active=w['id'] == 44) if w['output'] == 'DP-1' else w for w in desk_rows()]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())), ['workspace 40 is focused but not active'])
        rows = [dict(w, is_focused=False) for w in rows]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())), ['no workspace is focused'])

    def test_two_focused_rows(self):
        rows = [dict(w, is_focused=True) if w['id'] == 5 else w for w in desk_rows()]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())), ['the workspaces [40, 5] are all focused'])

    def test_a_bottom_row_that_holds_something(self):
        # niri adds an empty row beneath the bottom one immediately when a
        # window opens there or it gets a name. One test once opened a
        # window there lacking that row.
        self.assertEqual(self.problems(self.raw(desk_rows(), desk_windows() + [win(200, 43)])),
                         ['DP-1 lacks an empty workspace at the bottom'])
        rows = [dict(w, name='later') if w['id'] == 43 else w for w in desk_rows()]
        self.assertEqual(self.problems(self.raw(rows, desk_windows())),
                         ['DP-1 lacks an empty workspace at the bottom'])

    def test_without_a_monitor_every_row_is_on_no_output_and_none_is_active(self):
        # niri then keeps the rows containing windows or a name in one list,
        # and focuses none. Monitors that niri merely powers off keep their
        # outputs.
        kept = renumbered([dict(w, output=None, is_active=False, is_focused=False) for w in desk_rows()
                           if w['id'] not in (44, 43, 39, 36)])
        self.assertEqual(self.problems(self.raw(kept, desk_windows())), [])
        kept[0]['is_active'] = True
        self.assertEqual(self.problems(self.raw(kept, desk_windows())),
                         ['the workspaces [41] are active on no output'])

    def test_the_wrapper_checks_the_state_it_is_handed(self):
        # It guards the tests solely for as long as it runs the check.
        state = self.raw([dict(w, is_active=True) if w['id'] == 43 else w for w in desk_rows()], desk_windows())
        with self.assertRaisesRegex(AssertionError, 'DP-1 has the active workspaces'):
            checking(niri_state.State.apply)(state, {'WindowClosed': {'id': 4}})


if __name__ == '__main__':
    unittest.main()
