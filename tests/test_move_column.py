"""Tests for move-column.py: python3 -B tests/test_move_column.py

The helper runs as niri starts it, as a process of its own, against the
stand-in for niri of niri_stand_in.py. "niri msg action" is a stand-in as
well: it sends the action to the socket in JSON, as the real one does.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest

# Imported first: it keeps the tests away from the session of the user.
import niri_stand_in
from niri_stand_in import FakeNiri, run, wait_for
import niri_state

# What niri msg action sends for the actions in workspace-sorting.kdl, as
# "niri msg --print-request action ..." shows it, with the focus following
# the column unless --focus false says otherwise. Like niri, it refuses an
# action it does not know with exit status 2.
NIRI_MSG = f'''#!{sys.executable} -B
import os, sys
sys.path.insert(0, {niri_stand_in.HELPERS!r})
import niri_state
msg, action, name, *rest = sys.argv[1:]
focus = True
if '--focus' in rest:
    at = rest.index('--focus')
    focus = {{'true': True, 'false': False}}[rest[at + 1]]
    del rest[at:at + 2]
known = {{'move-column-to-workspace': lambda index: {{'reference': {{'Index': int(index)}}, 'focus': focus}},
         'move-column-to-workspace-down': lambda: {{'focus': focus}},
         'move-column-to-workspace-up': lambda: {{'focus': focus}},
         'move-column-to-new-workspace-above': lambda: {{'reference': None, 'focus': focus}},
         'move-column-to-new-workspace-below': lambda: {{'reference': None, 'focus': focus}},
         'move-column-to-monitor-left': lambda: {{}}}}
if (msg, action) != ('msg', 'action') or name not in known:
    print(f"error: unrecognized subcommand '{{name}}'", file=sys.stderr)
    sys.exit(2)
body = known[name](*rest)
niri_state.ask(os.environ['NIRI_SOCKET'], {{'Action': {{''.join(p.capitalize() for p in name.split('-')): body}}}})
'''
DOWN, UP, LEFT = 'move-column-to-workspace-down', 'move-column-to-workspace-up', 'move-column-to-monitor-left'
ABOVE, BELOW = 'move-column-to-new-workspace-above', 'move-column-to-new-workspace-below'


class MoveColumnTest(unittest.TestCase):
    """What becomes of the rows and their names when a key binding moves a column.

    Each output's rows are given as (id, name, window ids), from top to
    bottom. Unless a test says otherwise, niri runs as Ditana configures it,
    without an empty row at the top, and no row counts as declared in
    config.kdl.
    """

    def start(self, rows, focus, others=(), **options):
        """niri with rows on DP-1 and others on HDMI-A-1, on its left, and the window focus focused on the active row."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'niri.sock')
        self.bin = os.path.join(tmp.name, 'bin')
        os.mkdir(self.bin)
        with open(os.path.join(self.bin, 'niri'), 'w') as f:
            f.write(NIRI_MSG)
        os.chmod(os.path.join(self.bin, 'niri'), 0o755)
        outputs = {'DP-1': rows, **({'HDMI-A-1': others} if others else {})}
        active = {output: rows[0][0] for output, rows in outputs.items()}
        self.niri = FakeNiri(self.path, outputs, active, focus, **options)
        self.addCleanup(self.niri.close)

    def declare(self, *row_ids):
        """Notes the rows with row_ids as declared in config.kdl, as named-workspaces.py notes them once it has seen them."""
        niri_state.write_declared(self.path, row_ids)

    def move(self, *action):
        """Runs move-column.py with action, as a key binding does, and waits until niri has tidied up after the switch of rows."""
        done = run('move-column.py', *action, NIRI_SOCKET=self.path, PATH=self.bin)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, '', ''))
        wait_for(lambda: self.niri.animation is None)

    def rows(self, output='DP-1'):
        """The rows of output in the form start() takes, without the last one, which is always empty."""
        names = self.niri.names()
        return [(i, names[i], self.niri.holding(i)) for i in self.niri.order(output)][:-1]

    def shown(self, output='DP-1'):
        """The row that output shows, and the focused window."""
        return self.niri.active[output], self.niri.focus

    def test_the_last_window_takes_its_row_along_when_it_joins_others(self):
        # niri would keep mail, empty, for good. The other row has a name of
        # its own and keeps it. The focus goes along with the column.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'web', [101, 102])])
        self.assertEqual(self.shown(), (2, 101))

    def test_the_same_upwards(self):
        self.start([(1, 'web', [102]), (2, 'mail', [101]), (3, None, [])], 101)
        self.move(UP)
        self.assertEqual(self.rows(), [(1, 'web', [101, 102])])

    def test_a_declared_row_keeps_its_name_when_its_last_window_moves_away(self):
        # chat is declared in config.kdl, so that a rule such as
        # open-on-workspace "chat" goes on finding it, as named-workspaces.py
        # keeps it after a drag. niri keeps it, empty.
        self.start([(1, 'chat', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.declare(1)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(1, 'chat', []), (2, 'web', [101, 102])])
        self.assertEqual(len(self.niri.actions()), 1)

    def test_the_name_goes_along_into_an_empty_row(self):
        # The empty row at the bottom takes the place of mail, so that
        # nothing seems to have happened.
        self.start([(1, 'mail', [101]), (2, None, [])], 101)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'mail', [101])])

    def test_the_name_goes_along_into_the_empty_row_at_the_top(self):
        # With empty-workspace-above-first.
        self.start([(1, None, []), (2, 'mail', [101]), (3, None, [])], 101)
        self.move(UP)
        self.assertEqual(self.rows()[1:], [(1, 'mail', [101])])

    def test_the_name_goes_along_to_the_end(self):
        # Mod+Ctrl+9 with fewer than nine rows leads to the last one.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move('move-column-to-workspace', '9')
        self.assertEqual(self.rows(), [(2, 'web', [102]), (3, 'mail', [101])])

    def test_the_name_replaces_that_of_an_empty_row(self):
        # A row that was named while empty.
        self.start([(1, 'mail', [101]), (2, 'later', []), (3, None, [])], 101)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'mail', [101])])

    def test_a_declared_row_passes_its_name_on_to_no_empty_row(self):
        self.start([(1, 'chat', [101]), (2, None, [])], 101)
        self.declare(1)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(1, 'chat', []), (2, None, [101])])

    def test_an_empty_declared_row_keeps_its_own_name(self):
        # later is declared, and stays what config.kdl calls it; mail goes
        # without its name, as it does where it joins other windows.
        self.start([(1, 'mail', [101]), (2, 'later', []), (3, None, [])], 101)
        self.declare(2)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'later', [101])])

    def test_named_workspaces_py_tells_which_rows_are_declared(self):
        # As niri starts the two: named-workspaces.py takes chat, which
        # niri reports with its name from the start, for a declared row,
        # and notes it beside niri's socket, where move-column.py finds it.
        self.start([(1, 'chat', [101]), (2, None, [102]), (3, None, [])], 101)
        watcher = subprocess.Popen([sys.executable, '-B', os.path.join(niri_stand_in.HELPERS, 'named-workspaces.py')],
                                   env=dict(os.environ, NIRI_SOCKET=self.path), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(watcher.wait, 5)
        self.addCleanup(watcher.kill)
        wait_for(lambda: niri_state.read_declared(self.path) == {1})
        self.move(DOWN)
        self.assertEqual(self.rows(), [(1, 'chat', []), (2, None, [101, 102])])
        self.assertEqual(len(self.niri.actions()), 1)

    def test_without_a_note_that_can_be_read_no_row_counts_as_declared(self):
        # named-workspaces.py does not run, has not yet seen niri's rows, or
        # what lies in place of its note is none of its notes: chat's name
        # goes along, as a name given in the running session does, and
        # nothing holds up the move.
        for note in (None, '[1, '):
            with self.subTest(note=note):
                self.start([(1, 'chat', [101]), (2, None, [])], 101)
                if note is not None:
                    with open(niri_state.declared_path(self.path), 'w') as f:
                        f.write(note)
                self.move(DOWN)
                self.assertEqual(self.rows(), [(2, 'chat', [101])])

    def test_a_column_of_two_windows_moves_as_one(self):
        self.start([(1, 'mail', [101, 102]), (2, None, [])], 101, columns=[(101, 102)])
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'mail', [101, 102])])

    def test_a_lone_floating_window_takes_the_name_along(self):
        self.start([(1, 'mail', [101]), (2, None, [])], 101, floating=[101])
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'mail', [101])])

    def test_a_row_that_keeps_a_window_keeps_its_name(self):
        # The new row gets none, as niri has it.
        self.start([(1, 'mail', [101, 102]), (2, None, [])], 102)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(1, 'mail', [101]), (2, None, [102])])
        self.assertEqual(len(self.niri.actions()), 1)

    def test_where_the_focus_stays_behind_the_row_left_empty_stays_without_its_name(self):
        # --focus false leaves mail shown, and niri never removes the row
        # that a monitor shows. Without its name, it goes once the monitor
        # shows another one.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move(DOWN, '--focus', 'false')
        self.assertEqual(self.rows(), [(1, None, []), (2, 'web', [101, 102])])
        self.assertEqual(self.shown(), (1, None))

    def test_a_column_goes_into_a_new_row_right_below_and_the_focus_with_it(self):
        # Mod+Ctrl+Shift+Page_Down. The row it leaves keeps its name, and the
        # new one, which niri adds with the id 1001, gets none.
        self.start([(1, 'mail', [101, 102]), (2, 'web', [103]), (3, None, [])], 102)
        self.move(BELOW)
        self.assertEqual(self.rows(), [(1, 'mail', [101]), (1001, None, [102]), (2, 'web', [103])])
        self.assertEqual(self.shown(), (1001, 102))

    def test_or_right_above(self):
        self.start([(1, 'mail', [101]), (2, 'web', [102, 103]), (3, None, [])], 103)
        self.move(ABOVE)
        self.assertEqual(self.rows(), [(1, 'mail', [101]), (1001, None, [103]), (2, 'web', [102])])
        self.assertEqual(self.shown(), (1001, 103))

    def test_a_lone_column_takes_the_name_into_its_new_row(self):
        # niri moves it all the same, into a row that held no window before,
        # so the name goes along, and the row looks as it did.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move(ABOVE)
        self.assertEqual(self.rows(), [(1001, 'mail', [101]), (2, 'web', [102])])

    def test_below_the_last_row_with_windows_the_empty_row_at_the_bottom_takes_the_column(self):
        # niri adds no row there, but a new empty one below.
        self.start([(1, 'mail', [101, 102]), (2, None, [])], 102)
        self.move(BELOW)
        self.assertEqual(self.rows(), [(1, 'mail', [101]), (2, None, [102])])
        self.assertEqual(self.shown(), (2, 102))

    def test_with_an_empty_row_at_the_top_the_new_row_comes_below_it(self):
        # With empty-workspace-above-first, niri's empty row stays the first.
        self.start([(1, None, []), (2, 'mail', [101, 102]), (3, None, [])], 102)
        self.move(ABOVE)
        self.assertEqual(self.rows(), [(1, None, []), (1001, None, [102]), (2, 'mail', [101])])

    def test_without_a_focused_window_no_new_row_comes(self):
        self.start([(1, 'later', []), (2, 'web', [102]), (3, None, [])], None)
        for action in (ABOVE, BELOW):
            self.move(action)
        self.assertEqual(self.rows(), [(1, 'later', []), (2, 'web', [102])])

    def test_a_row_without_a_name_is_left_to_niri(self):
        self.start([(1, None, [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'web', [101, 102])])
        self.assertEqual(len(self.niri.actions()), 1)

    def test_a_name_that_looks_like_a_number_is_not_taken_for_an_index(self):
        # niri's command line reads the name "2" as the second row, whose
        # name would be gone then. The helper refers to a row by its id.
        self.start([(1, '2', [101]), (2, 'web', [102]), (3, None, [])], 101)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'web', [101, 102])])

    def test_a_move_that_leads_nowhere_changes_nothing(self):
        # Up from the first row. niri answers it like any other move.
        self.start([(1, 'mail', [101]), (2, None, [])], 101)
        self.move(UP)
        self.assertEqual(self.rows(), [(1, 'mail', [101])])
        self.assertEqual(len(self.niri.actions()), 1)

    def test_an_empty_named_row_keeps_its_name_where_there_is_nothing_to_move(self):
        # The user named it a moment ago and has opened no window there yet.
        self.start([(1, 'later', []), (2, 'web', [102]), (3, None, [])], None)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(1, 'later', []), (2, 'web', [102])])

    def test_a_row_left_for_another_monitor_stays_there_without_its_name(self):
        # niri never removes the row that a monitor shows. Without its name,
        # it goes once that monitor shows another one.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101,
                   others=[(11, 'music', [111]), (12, None, [])])
        self.move(LEFT)
        self.assertEqual(self.rows(), [(1, None, []), (2, 'web', [102])])
        self.assertEqual(self.rows('HDMI-A-1'), [(11, 'music', [101, 111])])

    def test_the_name_goes_along_to_an_empty_row_on_another_monitor(self):
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101, others=[(11, None, [])])
        self.move(LEFT)
        self.assertEqual(self.rows(), [(1, None, []), (2, 'web', [102])])
        self.assertEqual(self.rows('HDMI-A-1'), [(11, 'mail', [101])])

    def test_only_one_helper_moves_something_at_a_time(self):
        # row-order.py and a second key press wait until this one is done, and
        # it waits for them, but not forever.
        self.start([(1, 'mail', [101]), (2, 'web', [102]), (3, None, [])], 101)
        held = niri_state.take_lock(self.path)
        started = time.monotonic()
        done = run('move-column.py', DOWN, NIRI_SOCKET=self.path, PATH=self.bin)
        self.assertGreaterEqual(time.monotonic() - started, niri_state.LOCK_WAIT)
        self.assertEqual((done.returncode, self.niri.requests), (1, []))
        self.assertIn('kept the lock', done.stderr)
        os.close(held)
        self.move(DOWN)
        self.assertEqual(self.rows(), [(2, 'web', [101, 102])])

    def test_an_action_that_niri_refuses_changes_nothing(self):
        # A mistake in a key binding; niri msg says what it is.
        self.start([(1, 'mail', [101]), (2, None, [])], 101)
        done = run('move-column.py', 'move-column-sideways', NIRI_SOCKET=self.path, PATH=self.bin)
        self.assertEqual(done.returncode, 2)
        self.assertIn('move-column-sideways', done.stderr)
        self.assertEqual(self.niri.actions(), [])

    def test_without_an_action_or_without_niri_it_says_so(self):
        done = run('move-column.py')
        self.assertEqual(done.returncode, 2)
        self.assertIn('usage', done.stderr)
        for path, reason in ((None, 'NIRI_SOCKET is not set'), ('/nonexistent/niri.sock', 'FileNotFoundError')):
            with self.subTest(path=path):
                done = run('move-column.py', DOWN, NIRI_SOCKET=path)
                self.assertEqual(done.returncode, 1)
                self.assertIn(reason, done.stderr)
                self.assertNotIn('Traceback', done.stderr)


if __name__ == '__main__':
    unittest.main()
