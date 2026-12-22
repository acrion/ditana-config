"""Tests for named-workspaces.py: python3 -B tests/test_named_workspaces.py

The watcher runs against the stand-in for niri of niri_stand_in.py, which
closes windows, drags them with the mouse, locks the screen, and loses its
monitors and gets them back, reporting each the way niri does: the rows
first, then the windows, in one refresh. The rules are the ones the module
docstring describes.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

# Imported first: it keeps the tests away from the session of the user.
import niri_stand_in
from niri_stand_in import FakeNiri, run, wait_for
import niri_state

named = niri_stand_in.load('named-workspaces.py')
SCRIPT = os.path.join(niri_stand_in.HELPERS, 'named-workspaces.py')

# Each output's rows, from top to bottom: (id, name, window ids). DP-1 is
# configured with empty-workspace-above-first, so that it has an empty row at
# the top, HDMI-A-1 without it, as Ditana configures niri.
LAYOUT = {
    'DP-1': [(10, None, []), (11, None, [101]), (12, None, [102]), (13, None, [103]),
             (14, None, [104, 105]), (15, None, [])],
    'HDMI-A-1': [(21, None, [201]), (22, None, [202]), (23, None, [])],
}
ACTIVE = {'DP-1': 12, 'HDMI-A-1': 21}
# The names the rows of LAYOUT get in the running session, by the id of the
# row. The watcher leaves alone a row that has a name when it first sees it,
# as one declared in config.kdl, so the rows get theirs once it has seen them.
NAMES = {11: 'mail', 12: 'notes', 14: 'build', 21: 'music'}


class Watching(unittest.TestCase):
    """The watcher against the stand-in for niri, which start() sets up."""

    def start(self, layout, names):
        """niri with layout, the watcher following it, and names given to its rows as Mod+N gives them, by the id of the row.

        What the tests look at is what the watcher sends from then on.
        """
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'niri.sock')
        self.niri = FakeNiri(self.path, layout, ACTIVE, 102)
        self.logs = []
        self.watcher = named.Watcher(named.sender(self.path), named.publisher(self.path, self.logs.append))
        self.thread = threading.Thread(target=named.run, args=(self.path, self.watcher, self.logs.append),
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        wait_for(self.watcher.state.ready)
        for row_id, name in names.items():
            self.name(row_id, name)
        wait_for(lambda: all(self.watcher.state.workspaces[i]['name'] == n for i, n in names.items()))
        with self.niri.lock:
            self.niri.requests.clear()

    def stop(self):
        self.niri.close()
        self.thread.join(5)

    def names(self):
        """The names on DP-1, by the id of the row."""
        names = self.niri.names()
        return {i: names[i] for i in self.niri.order() if names[i] is not None}

    def quiet(self):
        """Waits long enough for the watcher to have acted on what it was sent, and for niri to report it."""
        time.sleep(0.3)

    def name(self, row_id, name):
        """Mod+N names the row (rename-niri-workspace)."""
        self.assertEqual(niri_state.request(self.path, niri_state.set_name(row_id, name)), {'Ok': 'Handled'})


class WatcherTest(Watching):
    """The watcher against the stand-in for niri, on rows named in the running session."""

    def setUp(self):
        self.start(LAYOUT, NAMES)

    def test_a_named_row_whose_last_window_is_dragged_away_gives_up_its_name(self):
        # The row would stay in niri, empty, indefinitely; once it is
        # unnamed, niri removes it. build, which got the window, keeps its
        # own name.
        self.niri.drag(102)
        self.niri.drop(102, 14)
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'mail', 14: 'build'})

    def test_an_empty_row_the_window_is_dropped_on_takes_the_name_over(self):
        # The name goes with its window, as move-column.py takes it along
        # when a column is shifted by keybind into a row that previously
        # held none.
        self.niri.drag(102)
        self.niri.drop(102, 15)
        wait_for(lambda: 12 not in self.niri.order())
        wait_for(lambda: self.niri.names()[15] == 'notes')
        self.assertEqual(self.names(), {11: 'mail', 14: 'build', 15: 'notes'})

    def test_an_empty_row_takes_the_name_over_in_place_of_its_own(self):
        # A row named while empty (Mod+N on the empty bottom row) remains a
        # row that never contained windows.
        self.niri.switch(15, None)
        self.name(15, 'later')
        self.niri.switch(12, 102)
        self.niri.drag(102)
        self.niri.drop(102, 15)
        wait_for(lambda: self.niri.names()[15] == 'notes')
        self.assertEqual(self.names(), {11: 'mail', 14: 'build', 15: 'notes'})

    def test_a_row_that_keeps_a_window_keeps_its_name(self):
        self.niri.drag(105)
        self.niri.drop(105, 13)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_a_drop_on_the_row_the_window_came_from_changes_nothing(self):
        # Prior to the drop, the row remains vacant, yet it is not left.
        self.niri.drag(102)
        self.quiet()
        self.niri.drop(102, 12)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_an_unnamed_row_is_left_to_niri(self):
        # niri eliminates it on its own once no content remains within it.
        self.niri.drag(103)
        self.niri.drop(103, 11)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.assertNotIn(13, self.niri.order())

    def test_a_column_moved_by_keybind_is_left_to_move_column_py(self):
        # niri reports such a move as a window that changes its row
        # instantly, whereas a drag keeps it on no workspace in between.
        self.niri.move_column_into(102, 13)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_a_named_row_whose_last_window_closes_keeps_its_name_while_it_is_shown(self):
        # The row keeps its name while it is shown, so that a window opened
        # there in the meantime keeps it; once its monitor displays a
        # different row, the name goes, and niri removes the row.
        self.niri.close_window(102)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.niri.switch(13, 103)
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'mail', 14: 'build'})

    def test_without_an_empty_top_row_the_first_row_goes_as_well(self):
        # On HDMI-A-1 the first row is one like any other.
        self.niri.close_window(201)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.niri.switch(22, 202)
        wait_for(lambda: self.niri.order('HDMI-A-1') == [22, 23])

    def test_a_window_opened_in_the_meantime_keeps_the_name(self):
        self.niri.close_window(102)
        self.niri.open_window(106, 12)
        self.niri.switch(13, 103)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.assertEqual(self.names(), {11: 'mail', 12: 'notes', 14: 'build'})

    def test_a_row_named_while_empty_stays_until_a_window_closes_in_it(self):
        # Mod+N on the empty bottom row, which causes niri to insert a
        # row beneath it, followed by a switch away.
        self.niri.switch(15, None)
        self.name(15, 'later')
        self.niri.switch(13, 103)
        self.quiet()
        self.assertEqual(self.names(), {11: 'mail', 12: 'notes', 14: 'build', 15: 'later'})

    def test_a_row_renamed_in_the_meantime_stays(self):
        self.niri.close_window(102)
        self.name(12, 'journal')
        self.niri.switch(13, 103)
        self.quiet()
        self.assertEqual(self.names(), {11: 'mail', 12: 'journal', 14: 'build'})

    def test_while_its_monitor_is_away_nothing_happens_until_it_shows_another_row(self):
        # niri loses the monitors and gets them back, as with monitors that
        # drop off in their standby: niri keeps the row on no output in the
        # interim and shows it once more afterwards.
        self.niri.close_window(102)
        self.niri.unplug()
        wait_for(lambda: self.watcher.state.workspaces[12]['output'] is None)
        self.niri.plug_in()
        wait_for(lambda: self.watcher.state.workspaces[12]['output'] == 'DP-1')
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.niri.switch(13, 103)
        wait_for(lambda: 12 not in self.niri.order())

    def test_a_row_whose_last_window_closes_without_a_monitor_goes_once_its_monitor_shows_another_row(self):
        # mail's last window ends while niri has no monitor, so the row has
        # no monitor to wait on. When the monitors are back, DP-1 shows
        # notes, the row it showed last, and mail goes. Noted without a
        # monitor, the row used to wait for one for good.
        self.niri.unplug()
        wait_for(lambda: self.watcher.state.workspaces[11]['output'] is None)
        self.niri.close_window(101)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.niri.plug_in()
        wait_for(lambda: 11 not in self.niri.order())
        self.assertEqual(self.names(), {12: 'notes', 14: 'build'})

    def test_a_name_that_niri_drops_while_the_screen_is_locked_goes_once_niri_takes_it(self):
        # A build in a terminal on build, which no monitor shows, ends while
        # the screen is locked. niri drops the action that takes the name
        # off and answers it as handled all the same; once the screen is
        # unlocked, the next switch takes the name. A row taken for done once
        # niri had answered used to stay for good.
        self.niri.lock_screen()
        self.niri.close_window(104)
        self.niri.close_window(105)
        wait_for(lambda: self.niri.requests)
        self.quiet()
        self.assertEqual(self.names(), {11: 'mail', 12: 'notes', 14: 'build'})
        self.niri.unlock_screen()
        self.niri.switch(13, 103)
        wait_for(lambda: 14 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'mail', 12: 'notes'})

    def test_rows_named_in_the_session_are_not_noted_as_declared(self):
        # The note is there all the same, empty, in place of one that an
        # earlier niri with the same socket may have left.
        self.assertEqual(niri_state.read_declared(self.path), frozenset())
        self.assertTrue(os.path.exists(niri_state.declared_path(self.path)))

    def test_an_event_it_cannot_read_is_logged_by_its_kind_and_the_rules_go_on(self):
        # A niri-git that writes an event differently; what it holds may be
        # a window's title, so nothing about it is recorded in the log.
        with self.niri.lock:
            self.niri.push({'WindowClosed': {'id': 'Bank statement'}})
        wait_for(lambda: self.logs)
        self.assertEqual(self.logs, ['cannot read a WindowClosed event: TypeError'])
        self.niri.close_window(102)
        self.niri.switch(13, 103)
        wait_for(lambda: 12 not in self.niri.order())

    def test_connects_again_when_niri_drops_the_stream(self):
        # niri terminates the stream of a reader that falls behind; the
        # watcher starts anew from niri's next burst.
        self.niri.drop_streams()
        wait_for(lambda: self.niri.stream_count == 2)
        wait_for(self.watcher.state.ready)
        self.niri.close_window(102)
        self.niri.switch(13, 103)
        wait_for(lambda: 12 not in self.niri.order())

    def reconnected(self, *meanwhile):
        """niri drops the stream, and meanwhile happens before the watcher is back: under the stand-in's lock, the
        watcher can neither ask whether niri is still there nor connect again."""
        with self.niri.lock:
            self.niri.drop_streams()
            for step in meanwhile:
                step()
        wait_for(lambda: self.niri.stream_count == 2)
        wait_for(lambda: self.watcher.state.ready())
        self.quiet()

    def test_a_row_still_shown_after_a_reconnect_keeps_waiting_for_a_switch(self):
        # notes loses its last window, and niri drops the stream before
        # any further action. In the next stream, notes remains visible,
        # so it keeps its name until its monitor shows another row.
        self.niri.close_window(102)
        self.reconnected()
        self.assertEqual(self.niri.actions(), [])
        self.niri.switch(13, 103)
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'mail', 14: 'build'})

    def test_a_switch_while_the_stream_is_down_takes_the_name(self):
        # Pressing Mod+Page_Down takes the user to row 13 before the
        # watcher's return. The next stream shows notes as empty, still
        # named and no longer shown.
        self.niri.close_window(102)
        self.reconnected(lambda: self.niri.switch(13, 103))
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'mail', 14: 'build'})

    def test_a_window_opened_while_the_stream_is_down_keeps_the_name(self):
        # A window opens on notes, and then Mod+Page_Down leads to row 13,
        # both before the watcher is back: notes holds a window once
        # more, which the next stream communicates only following the
        # rows.
        self.niri.close_window(102)
        self.reconnected(lambda: self.niri.open_window(106, 12), lambda: self.niri.switch(13, 103))
        self.assertEqual(self.niri.actions(), [])
        self.assertEqual(self.names(), {11: 'mail', 12: 'notes', 14: 'build'})


class DeclaredTest(Watching):
    """Rows that niri reports with their name from the start, as it does those declared in config.kdl.

    chat is declared and holds a window, later is declared and empty, and
    notes gets its name in the running session.
    """

    def setUp(self):
        layout = dict(LAYOUT, **{'DP-1': [(10, None, []), (11, 'chat', [101]), (12, None, [102]),
                                          (13, 'later', []), (15, None, [])]})
        self.start(layout, {12: 'notes'})

    def test_a_declared_row_keeps_its_name_after_its_last_window_has_closed(self):
        # A rule such as open-on-workspace "chat" goes on finding it.
        self.niri.switch(11, 101)
        self.niri.close_window(101)
        self.niri.switch(12, 102)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.assertEqual(self.names(), {11: 'chat', 12: 'notes', 13: 'later'})

    def test_a_declared_row_keeps_its_name_when_its_last_window_is_dragged_away(self):
        self.niri.drag(101)
        self.niri.drop(101, 12)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])

    def test_an_empty_declared_row_does_not_take_the_name_of_a_window_dropped_on_it(self):
        # notes loses its last window to later, which keeps its own name,
        # and notes goes with its name.
        self.niri.drag(102)
        self.niri.drop(102, 13)
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'chat', 13: 'later'})

    def test_a_row_that_niri_adds_with_its_name_is_left_alone_as_well(self):
        # niri loads a config.kdl that declares one more workspace, which
        # it creates with that name.
        logs = self.niri.declare('logs')
        self.niri.open_window(106, logs)
        self.niri.close_window(106)
        self.niri.switch(12, 102)
        self.quiet()
        self.assertEqual(self.niri.actions(), [])
        self.assertIn(logs, self.names())

    def test_the_declared_rows_are_noted_for_move_column_py(self):
        # Beside niri's socket, where move-column.py takes them from, so
        # that a move by key leaves them alone as well. notes, named in the
        # session, is not among them, and a row that niri adds with its
        # name joins them.
        self.assertEqual(niri_state.read_declared(self.path), {11, 13})
        logs = self.niri.declare('logs')
        wait_for(lambda: niri_state.read_declared(self.path) == {11, 13, logs})

    def test_a_row_named_in_the_session_goes_as_before(self):
        self.niri.close_window(102)
        self.niri.switch(11, 101)
        wait_for(lambda: 12 not in self.niri.order())
        self.assertEqual(self.names(), {11: 'chat', 13: 'later'})

    def test_a_new_event_stream_makes_no_row_a_declared_one(self):
        # A new stream reports every row with its name from its start, as
        # niri's start does. What the watcher has seen on the stream before
        # decides.
        self.niri.drop_streams()
        wait_for(lambda: self.niri.stream_count == 2)
        wait_for(self.watcher.state.ready)
        self.niri.close_window(102)
        self.niri.switch(11, 101)
        wait_for(lambda: 12 not in self.niri.order())


class NoteTest(unittest.TestCase):
    """The note of the declared rows where it cannot be written."""

    def test_the_watcher_says_so_and_tries_again_with_the_next_report_of_the_rows(self):
        # The runtime directory is full, say. Until the note is written,
        # move-column.py takes chat for a row named in the session, and the
        # watcher goes on with its rules; niri reports the rows anew with
        # every change of them.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'run', 'niri.sock')
        logs = []
        watcher = named.Watcher(lambda request: None, named.publisher(path, logs.append))
        rows = {'WorkspacesChanged': {'workspaces': [niri_stand_in.ws(1, 1, 'DP-1', 'chat', True, True),
                                                     niri_stand_in.ws(2, 2, 'DP-1')]}}
        watcher.handle(rows)
        self.assertEqual(len(logs), 1)
        self.assertIn('cannot note the declared workspaces for move-column.py: FileNotFoundError', logs[0])
        os.mkdir(os.path.dirname(path))
        watcher.handle(rows)
        self.assertEqual(niri_state.read_declared(path), {1})
        self.assertEqual(len(logs), 1)


class ProcessTest(unittest.TestCase):
    """The watcher as niri starts it: a process with niri's environment."""

    def test_one_instance_per_niri_that_ends_with_its_niri(self):
        # Started twice for the same niri, two watchers would transmit
        # each action twice; the second terminates immediately, and the
        # first persists until niri is gone, without a single word. notes
        # gets its name once the first one is there, as it would in the
        # running session.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        niri = FakeNiri(path, LAYOUT, ACTIVE, 102)
        self.addCleanup(niri.close)
        env = dict(os.environ, NIRI_SOCKET=path)
        first = subprocess.Popen([sys.executable, '-B', SCRIPT], env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(first.wait, 5)
        self.addCleanup(first.kill)
        wait_for(lambda: niri.stream_count == 1)
        second = run('named-workspaces.py', NIRI_SOCKET=path)
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, '', ''))
        self.assertEqual(niri_state.request(path, niri_state.set_name(12, 'notes')), {'Ok': 'Handled'})
        niri.close_window(102)
        niri.switch(13, 103)
        wait_for(lambda: 12 not in niri.order())
        niri.close()
        self.assertEqual(first.wait(5), 0)
        self.assertEqual((first.stdout.read(), first.stderr.read()), ('', ''))
        first.stdout.close()
        first.stderr.close()

    def test_the_note_of_the_declared_rows_goes_with_its_niri(self):
        # A later niri may get the same socket, and has rows of its own
        # under the same ids. A second instance, which ends at once, leaves
        # the note of the first one alone.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, 'niri.sock')
        layout = dict(LAYOUT, **{'DP-1': [(10, None, []), (11, 'chat', [101])] + LAYOUT['DP-1'][2:]})
        niri = FakeNiri(path, layout, ACTIVE, 102)
        self.addCleanup(niri.close)
        first = subprocess.Popen([sys.executable, '-B', SCRIPT], env=dict(os.environ, NIRI_SOCKET=path),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(first.wait, 5)
        self.addCleanup(first.kill)
        wait_for(lambda: niri_state.read_declared(path) == {11})
        self.assertEqual(run('named-workspaces.py', NIRI_SOCKET=path).returncode, 0)
        self.assertEqual(niri_state.read_declared(path), {11})
        niri.close()
        self.assertEqual(first.wait(5), 0)
        self.assertFalse(os.path.exists(niri_state.declared_path(path)))

    def test_without_niri_socket_it_says_so(self):
        done = run('named-workspaces.py', NIRI_SOCKET=None)
        self.assertEqual(done.returncode, 1)
        self.assertIn('NIRI_SOCKET is not set', done.stderr)


if __name__ == '__main__':
    unittest.main()
