"""The strip: text is shown for a moment before it is sent, and can be cancelled. Time, tmux and the strip
itself are faked, except in StripProcess, which runs small shell scripts as the helper."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _env  # noqa: F401  (throwaway HOME, default config)
from quack import listen, strip
from test_send_gate import BUSY_BELOW, DIALOG, IDLE, Fake

SENT = [["-l", "hello"], ["Enter"]]


class FakeStrip(strip.NoStrip):
    def __init__(self):
        self.ready, self.shown, self.click = True, [], 0

    def show(self, state, text="", id=0, hold=0.0):
        self.shown.append((state, text, hold))

    def clicked(self, id):
        return self.click == id


class Hold(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        mock.patch.object(listen.time, "sleep").start()
        mock.patch.object(listen.time, "monotonic", lambda: self.now).start()
        self.addCleanup(mock.patch.stopall)

    def go(self, screens, hold=1.5):
        self.fake, self.strip = Fake(screens), FakeStrip()
        mock.patch.object(listen.subprocess, "run", self.fake.run).start()
        s = listen.Sender("%9", False, None, self.strip, hold)
        s.gate._screen = self.fake.screen
        return s

    def later(self, s, seconds, **kw):
        self.now += seconds
        s.tick(**kw)

    def test_sent_only_after_the_hold(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        self.assertEqual(self.strip.shown[-1], ("pending", "hello", 1.5))
        self.later(s, 1.4)
        self.assertEqual(self.fake.calls, [])
        self.later(s, 0.2)
        self.assertEqual(self.fake.calls, SENT)
        self.assertEqual(self.strip.shown[-1][0], "sent")

    def test_cancel_drops_it(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        self.assertTrue(s.cancel())
        self.later(s, 5)
        self.assertEqual(self.fake.calls, [])

    def test_click_drops_it_even_when_the_time_is_up(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        self.strip.click = s.pending_id
        self.later(s, 5)
        self.assertEqual(self.fake.calls, [])

    def test_late_click_on_an_old_text_leaves_the_new_one(self):
        s = self.go([IDLE])
        s.submit("first")
        s.tick()
        self.strip.click = s.pending_id
        s.release()
        s.submit("hello")
        s.tick()
        self.later(s, 2)
        self.assertEqual(self.fake.calls[-2:], SENT)

    def test_talking_on_stops_the_countdown_and_adds_words(self):
        s = self.go([IDLE])
        s.submit("fix the test")
        s.tick()
        s.turn_started()
        self.later(s, 10, in_turn=True)
        self.assertEqual(self.fake.calls, [])
        s.submit("and the docs")
        s.tick()
        self.later(s, 2)
        self.assertEqual(self.fake.calls, [["-l", "fix the test and the docs"], ["Enter"]])

    def test_noise_after_the_text_only_restarts_the_countdown(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        s.turn_started()
        self.later(s, 3, in_turn=True)
        self.later(s, 0.1)
        self.assertEqual(self.fake.calls, [])
        self.later(s, 1.6)
        self.assertEqual(self.fake.calls, SENT)

    def test_not_sent_in_the_moment_you_start_talking(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        self.later(s, 2, onset=True)
        self.assertEqual(self.fake.calls, [])

    def test_send_word_skips_the_countdown(self):
        s = self.go([IDLE])
        s.submit("hello")
        self.assertTrue(s.release())
        self.assertEqual(self.fake.calls, SENT)

    def test_said_while_busy_never_gets_enter_when_claude_finishes_during_the_hold(self):
        s = self.go([BUSY_BELOW, IDLE])
        s.submit("yes")
        self.assertEqual(self.strip.shown[-1][0], "held")
        self.later(s, 2)
        self.assertEqual(self.fake.calls, [["-l", "yes"]])

    def test_a_dialog_that_appears_during_the_hold_blocks_it(self):
        s = self.go([IDLE, DIALOG])
        s.submit("yes")
        s.tick()
        self.later(s, 2)
        self.assertEqual(self.fake.calls, [])

    def test_cancel_drops_held_text(self):
        s = self.go([BUSY_BELOW, IDLE])
        s.submit("yes")
        self.assertTrue(s.cancel())
        self.later(s, 5)
        self.assertEqual(self.fake.calls, [])

    def test_cancel_never_submits_text_already_in_the_box(self):
        s = self.go([BUSY_BELOW, IDLE])
        s.submit("yes")
        self.later(s, 2)
        self.assertTrue(s.cancel())
        self.assertNotIn(["Enter"], self.fake.calls)

    def test_cancel_with_nothing_to_drop_is_ordinary_text(self):
        self.assertFalse(self.go([IDLE]).cancel())
        self.assertEqual(listen.decide("Cancel that.", during_reply=False, was_barge=False, prompt=None)[0], "cancel")
        self.assertEqual(listen.decide("Cancel the build", during_reply=False, was_barge=False, prompt=None)[0], "send")

    def test_pause_drops_the_shown_text(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.pause()
        self.later(s, 5)
        self.assertEqual(self.fake.calls, [])

    def test_without_a_strip_or_hold_it_goes_at_once(self):
        s = self.go([IDLE], hold=0)
        s.submit("hello")
        self.assertEqual(self.fake.calls, SENT)
        s = self.go([IDLE])
        self.strip.ready = False
        s.submit("hello")
        self.assertEqual(self.fake.calls, SENT)

    def test_strip_that_dies_during_the_hold_loses_nothing(self):
        s = self.go([IDLE])
        s.submit("hello")
        s.tick()
        self.strip.ready = False
        self.later(s, 2)
        self.assertEqual(self.fake.calls, SENT)


class StripProcess(unittest.TestCase):
    def helper(self, body):
        path = Path(tempfile.mkdtemp()) / "helper"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        s = strip.Strip(path)
        self.addCleanup(s.p.wait)
        self.addCleanup(s.stop)
        return s

    def until(self, check):
        end = time.monotonic() + 5
        while not check() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(check())

    def test_ready_then_a_click(self):
        s = self.helper('echo ready; read line; echo "cancel 7"; read line\n')
        self.until(lambda: s.ready)
        s.show("pending", "hello", 7, 1.5)
        self.until(lambda: s.clicked(7))
        self.assertFalse(s.clicked(8))

    def test_a_helper_that_quits_is_not_ready(self):
        s = self.helper("echo ready; exit 1\n")
        s.p.wait()
        self.until(lambda: not s.ready)
        s.show("pending", "hello")  # no error

    def test_a_stuck_helper_does_not_block(self):
        s = self.helper("echo ready; exec sleep 30\n")
        self.until(lambda: s.ready)
        for _ in range(200):
            s.show("pending", "x" * 2000)
        self.assertFalse(s.ready)

    def test_missing_or_unwanted_helper(self):
        with mock.patch.object(strip, "HELPER", Path(os.devnull + "-none")):
            self.assertFalse(strip.start(True).ready)
        self.assertFalse(strip.start(False).ready)


if __name__ == "__main__":
    unittest.main()
