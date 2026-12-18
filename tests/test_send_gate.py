"""Send gate regression tests (security audit 18 Dec 2026). No tmux, mic or models: subprocess is recorded
and the screen is faked. Run: .venv/bin/python -m unittest discover tests"""
import unittest
from unittest import mock

import _env  # noqa: F401  (throwaway HOME, default config)
from quack import listen

IDLE = "some reply\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  ? for shortcuts\n"
BUSY_BELOW = "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  esc to interrupt\n"
BUSY_ABOVE = "✻ Thinking… (esc to interrupt)\n\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n  ? for shortcuts\n"
DIALOG = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n"


class Fake:
    def __init__(self, screens):
        self.screens, self.calls = list(screens), []

    def screen(self):
        return self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]

    def run(self, argv, **_):
        self.calls.append(argv[4:] if argv[:2] == ["tmux", "send-keys"] else argv)
        return mock.Mock(returncode=0, stdout="")


def sender(fake):
    s = listen.Sender("%9", False, None)
    s.gate._screen = fake.screen
    return s


class SendGate(unittest.TestCase):
    def setUp(self):
        self.p = mock.patch.object(listen.subprocess, "run")
        self.sleep = mock.patch.object(listen.time, "sleep")
        self.sleep.start()

    def tearDown(self):
        mock.patch.stopall()

    def go(self, screens):
        fake = Fake(screens)
        mock.patch.object(listen.subprocess, "run", fake.run).start()
        return fake, sender(fake)

    def test_idle_sends_with_enter(self):
        fake, s = self.go([IDLE])
        s.send("hello")
        self.assertEqual(fake.calls, [["-l", "hello"], ["Enter"]])

    def test_no_enter_when_a_dialog_appears_before_enter(self):
        fake, s = self.go([IDLE, DIALOG])
        s.send("hello")
        self.assertNotIn(["Enter"], fake.calls)

    def test_spinner_above_the_box_counts_as_working(self):
        self.assertEqual(listen.input_box(BUSY_ABOVE), (True, True))
        self.assertEqual(listen.input_box(BUSY_BELOW), (True, True))
        self.assertEqual(listen.input_box(IDLE), (True, False))

    def test_leading_mode_characters_are_removed(self):
        fake, s = self.go([IDLE])
        s.send("!echo quack-proof")
        s.send("/clear")
        self.assertEqual([c for c in fake.calls if c[0] == "-l"], [["-l", "echo quack-proof"], ["-l", "clear"]])

    def test_pause_drops_held_text(self):
        fake, s = self.go([BUSY_BELOW, BUSY_BELOW, IDLE])
        s.send("delete the old branches")
        s.pause()
        s.checked = 0
        s.tick()
        self.assertEqual(fake.calls, [])

    def test_held_text_is_typed_without_enter_until_send(self):
        fake, s = self.go([BUSY_BELOW, IDLE])
        s.send("yes go ahead")
        s.checked = 0
        s.tick()
        self.assertEqual(fake.calls, [["-l", "yes go ahead"]])
        self.assertTrue(s.press_enter())
        self.assertEqual(fake.calls[-1], ["Enter"])

    def test_send_word_does_nothing_without_typed_text(self):
        fake, s = self.go([IDLE])
        self.assertFalse(s.press_enter())

    def test_new_words_after_typed_text_join_with_a_space_and_go_with_enter(self):
        fake, s = self.go([BUSY_BELOW, IDLE])
        s.send("yes")
        s.checked = 0
        s.tick()
        s.send("and also the tests")
        self.assertEqual(fake.calls[-2:], [["-l", " and also the tests"], ["Enter"]])
        self.assertFalse(s.typed_without_enter)

    def test_send_word_refuses_when_the_box_is_gone(self):
        fake, s = self.go([BUSY_BELOW, IDLE, DIALOG])
        s.send("yes")
        s.checked = 0
        s.tick()
        self.assertTrue(s.press_enter())
        self.assertNotIn(["Enter"], fake.calls)

    def test_several_held_texts_go_as_one(self):
        fake, s = self.go([BUSY_BELOW, BUSY_BELOW, IDLE])
        s.send("first")
        s.send("second")
        s.checked = 0
        s.tick()
        self.assertEqual(fake.calls, [["-l", "first second"]])

    def test_nothing_is_sent_while_a_dialog_shows(self):
        fake, s = self.go([DIALOG])
        s.send("yes")
        s.checked = 0
        s.tick()
        self.assertEqual(fake.calls, [])
        self.assertEqual(s.waiting, ["yes"])

    def test_resume_after_pause_sends_new_text(self):
        fake, s = self.go([IDLE])
        s.pause()
        s.send("ignored while paused")
        s.checked = 0
        s.tick()
        self.assertEqual(fake.calls, [])
        self.assertEqual(s.waiting, [])
        s.resume()
        s.send("after resume")
        self.assertEqual(fake.calls, [["-l", "after resume"], ["Enter"]])

    def test_dry_run_and_no_target_never_call_tmux(self):
        fake = Fake([IDLE])
        mock.patch.object(listen.subprocess, "run", fake.run).start()
        listen.Sender("%9", True, None).send("hello")
        listen.Sender(None, False, None).send("hello")
        self.assertEqual(fake.calls, [])

    def test_only_mode_characters_sends_nothing(self):
        fake, s = self.go([IDLE])
        s.send("!/ ")
        self.assertEqual(fake.calls, [])

    def test_short_answer_in_the_spoken_reply_is_echo(self):
        self.assertNotIn("go ahead", listen.BARGE_COMMANDS)
        self.assertIn("stop", listen.BARGE_COMMANDS)


if __name__ == "__main__":
    unittest.main()
