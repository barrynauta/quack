"""Reading Claude Code's screen (input_box) and the Gate's idle/busy decision."""
import unittest
from unittest import mock

import _env
from quack import listen

RULE = "─" * 40
IDLE = f"reply text\n{RULE}\n❯ \n{RULE}\n  ? for shortcuts\n"
TYPED = f"{RULE}\n❯ half a sentence\n{RULE}\n"
OLD_BOX = f"╭{RULE}╮\n│ > \n╰{RULE}╯\n"
WORKING_BELOW = f"{RULE}\n❯ \n{RULE}\n  esc to interrupt\n"
WORKING_ABOVE = f"✻ Thinking… (12s · esc to interrupt)\n\n{RULE}\n❯ \n{RULE}\n"
OLD_TEXT_ABOVE = "the words esc to interrupt were in an old reply\n" + "line\n" * 10 + IDLE
DIALOG = "Bash command\n  rm -rf build\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n"
MENU = f"{RULE}\n❯ 1. Yes\n  2. No\n{RULE}\n"
DIALOG_UNDER_BOX = f"{RULE}\n❯ \n{RULE}\nDo you want to proceed?\n"
NO_RULE = "❯ \n"
EMPTY = ""


class InputBox(unittest.TestCase):
    def test_cases(self):
        cases = {
            "idle": (IDLE, (True, False)),
            "typed": (TYPED, (True, False)),
            "older box style": (OLD_BOX, (True, False)),
            "working below": (WORKING_BELOW, (True, True)),
            "working above": (WORKING_ABOVE, (True, True)),
            "old text far above": (OLD_TEXT_ABOVE, (True, False)),
            "permission dialog": (DIALOG, (False, False)),
            "menu": (MENU, (False, False)),
            "dialog text under box": (DIALOG_UNDER_BOX, (False, False)),
            "prompt without rules": (NO_RULE, (False, False)),
            "empty": (EMPTY, (False, False)),
        }
        for name, (screen, want) in cases.items():
            self.assertEqual(listen.input_box(screen), want, name)


class GateReady(unittest.TestCase):
    def gate(self, screen, state=None):
        path = None
        if state is not None:
            path = _env.HOME / "state"
            path.write_text(state + "\n")
        g = listen.Gate("%1", path)
        g._screen = lambda: screen
        return g

    def test_idle_screen_without_state_file(self):
        self.assertTrue(self.gate(IDLE).ready())

    def test_idle_state(self):
        self.assertTrue(self.gate(IDLE, "idle").ready())

    def test_dialog_never_ready(self):
        self.assertFalse(self.gate(DIALOG, "idle").ready())

    def test_working_never_ready(self):
        self.assertFalse(self.gate(WORKING_ABOVE, "idle").ready())
        self.assertFalse(self.gate(WORKING_BELOW, "idle").ready())

    def test_stale_busy_needs_a_calm_box_for_a_while(self):
        g = self.gate(IDLE, "busy")
        t = [100.0]
        with mock.patch.object(listen.time, "monotonic", lambda: t[0]):
            self.assertFalse(g.ready())
            t[0] += listen.STALE_BUSY_S - 0.1
            self.assertFalse(g.ready())
            t[0] += 0.2
            self.assertTrue(g.ready())

    def test_stale_busy_clock_restarts_when_the_box_goes(self):
        g = self.gate(IDLE, "busy")
        t = [100.0]
        with mock.patch.object(listen.time, "monotonic", lambda: t[0]):
            g.ready()
            g._screen = lambda: WORKING_ABOVE
            t[0] += 2
            self.assertFalse(g.ready())
            g._screen = lambda: IDLE
            t[0] += 2
            self.assertFalse(g.ready())

    def test_box_still_there(self):
        self.assertTrue(self.gate(TYPED).box_still_there())
        self.assertFalse(self.gate(DIALOG).box_still_there())
        self.assertFalse(self.gate(WORKING_BELOW).box_still_there())


if __name__ == "__main__":
    unittest.main()
