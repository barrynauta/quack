"""Push-to-talk: the key's name, a turn from key down to key up, and the helper that reports the key. No mic, no Mac."""
import io
import queue
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

import _env  # noqa: F401  (throwaway HOME, default config)
from quack import listen, strip


def sound(n):
    return np.full(listen.FRAME, n, dtype=np.int16)


class KeyName(unittest.TestCase):
    def test_other_names_and_order(self):
        self.assertEqual(listen.push_key("Ctrl + Alt + Space"), "control+option+space")
        self.assertEqual(listen.push_key("cmd+shift+T"), "shift+command+t")
        self.assertEqual(listen.push_key("F13"), "f13")

    def test_a_key_you_type_with_is_refused(self):
        for bad in ("space", "shift+a", "a", "", "control+", "control", "hyper+a", "f21", "+a"):
            with self.assertRaises(ValueError, msg=bad):
                listen.push_key(bad)

    def test_the_default_is_good(self):
        self.assertEqual(listen.push_key(listen.PUSH_KEY), "control+option+space")


class Turn(unittest.TestCase):
    def feed(self, p, n, before=()):
        return [p.frame(sound(i), before) for i in range(n)]

    def test_nothing_without_the_key(self):
        p = listen.Push()
        self.assertEqual(set(self.feed(p, 100)), {"idle"})
        self.assertFalse(p.active)

    def test_from_down_to_up_with_what_came_just_before_and_after(self):
        p = listen.Push()
        p.key("down")
        self.assertEqual(p.frame(sound(1), [sound(8), sound(9)]), "start")
        self.assertEqual(set(self.feed(p, 200)), {"more"}, "silence never ends a turn")
        p.key("up")
        self.assertEqual(self.feed(p, listen.PUSH_TAIL), ["more"] * (listen.PUSH_TAIL - 1) + ["end"])
        turn = p.take()
        self.assertEqual(len(turn), 3 + 200 + listen.PUSH_TAIL)
        self.assertEqual([t[0] for t in turn[:3]], [8, 9, 1])
        self.assertEqual(p.frame(sound(1), []), "idle")

    def test_a_key_that_slips_for_a_moment_stays_one_turn(self):
        p = listen.Push()
        p.key("down")
        self.feed(p, 10)
        p.key("up")
        self.feed(p, listen.PUSH_TAIL - 1)
        p.key("down")
        self.assertEqual(set(self.feed(p, 20)), {"more"})

    def test_a_stuck_key_ends_at_the_limit_and_needs_a_new_press(self):
        p = listen.Push()
        p.key("down")
        limit = -(-listen.MAX_TURN_S * listen.SR // listen.FRAME)
        self.assertEqual(self.feed(p, limit)[-1], "end")
        p.take()
        self.assertEqual(set(self.feed(p, 50)), {"idle"})
        p.key("up")
        p.key("down")
        self.assertEqual(p.frame(sound(1), []), "start")


class Helper(unittest.TestCase):
    def helper(self, body, **kw):
        path = Path(tempfile.mkdtemp()) / "helper"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        s = strip.Strip(path, **kw)
        self.addCleanup(s.p.wait)
        self.addCleanup(s.stop)
        return s

    def test_key_down_and_up_arrive_in_order(self):
        s, q = self.helper('echo ready; read l; case "$l" in *hotkey*f13*) echo "hotkey ok"; echo down; echo up; echo down;; esac; read l\n', visible=False), queue.Queue()
        self.assertEqual(s.reserve_key("f13", q.put), "")
        self.assertEqual([q.get(timeout=5) for _ in range(3)], ["down", "up", "down"])
        self.assertTrue(s.alive)
        self.assertFalse(s.ready, "not shown: text must not wait for a strip nobody sees")

    def test_a_helper_that_dies_lets_go_of_the_key(self):
        s, q = self.helper('echo ready; read l; echo "hotkey ok"; echo down; exit 1\n'), queue.Queue()
        s.reserve_key("f13", q.put)
        self.assertEqual([q.get(timeout=5) for _ in range(2)], ["down", "up"])

    def test_why_it_is_not_possible(self):
        self.assertIn("another app", self.helper('echo ready; read l; echo "hotkey taken"; read l\n').reserve_key("f13", print))
        self.assertIn("not a key", self.helper('echo ready; read l; echo "hotkey unknown"; read l\n').reserve_key("f13", print))
        self.assertIn("did not start", self.helper("exit 1\n").reserve_key("f13", print))
        self.assertIn("not there", strip.NoStrip().reserve_key("f13", print))


class FakeStrip(strip.NoStrip):
    alive = True

    def __init__(self, problem=""):
        self.problem, self.states = problem, []

    def reserve_key(self, key, on_key):
        self.key, self.on_key = key, on_key
        return self.problem

    def show(self, state, *a, **kw):
        self.states.append(state)


class Loop(unittest.TestCase):
    """The real loop, with a list instead of the mic and a Whisper that says how much it heard."""

    def run_loop(self, items, speaking=False, problem="", **args):
        self.strip, self.heard, self.sent = FakeStrip(problem), [], []
        self.speaker = mock.Mock(**{"speaking.return_value": speaking, "in_tail.return_value": False, "in_learning.return_value": False})
        a = SimpleNamespace(vad=3, file=None, inject="folder", strip=True, target=None, dry_run=True, model="m", language=None, prompt="",
                            aec=False, barge_in=True, mode="push", push_key="f13")
        a.__dict__.update(args)

        def feed(_folder, q):
            for i in [*items, None]:
                q.put(i)

        def text(audio):
            self.heard.append(round(len(audio) / listen.FRAME))
            return "run the tests"
        with mock.patch.object(listen.strip_app, "start", lambda *_a, **_k: self.strip), mock.patch.object(listen, "frames_from_inject", feed), \
             mock.patch.object(listen, "Speaker", lambda: self.speaker), mock.patch.object(listen, "Music"), \
             mock.patch.object(listen, "Transcriber", lambda *_: SimpleNamespace(text=text)), mock.patch.object(listen, "log"), \
             mock.patch.object(listen.Sender, "submit", lambda _s, t: self.sent.append(t)):
            listen.run(a)

    def test_only_what_is_said_with_the_key_down_is_heard(self):
        room = [sound(5000)] * 60
        self.run_loop([*room, "down", *[sound(1)] * 40, "up", *room])
        self.assertEqual(self.heard, [listen.PREROLL + 40 + listen.PUSH_TAIL])
        self.assertEqual(self.sent, ["run the tests"])

    def test_two_presses_while_whisper_is_busy_are_both_heard(self):
        one = ["down", *[sound(1)] * 40, "up", *[sound(0)] * 20]
        self.run_loop([*one, *one])
        self.assertEqual(len(self.sent), 2)

    def test_a_slip_is_ignored(self):
        self.run_loop([*[sound(0)] * 20, "down", *[sound(1)] * 3, "up", *[sound(0)] * 20])
        self.assertEqual(self.heard, [])
        self.assertEqual(self.strip.states[-1], "hide")

    def test_the_key_stops_a_reply(self):
        self.run_loop(["down", *[sound(1)] * 40, "up", *[sound(0)] * 20], speaking=True)
        self.speaker.stop.assert_called_once()
        self.assertEqual(self.sent, ["run the tests"])

    def test_no_key_means_no_mic(self):
        for args in ({"problem": "f13 is used by another app"}, {"push_key": "a"}):
            with self.assertRaises(SystemExit) as e:
                self.run_loop([], **args)
            self.assertEqual(e.exception.code, 2)
        self.assertEqual(self.heard, [])

    def test_a_typo_in_the_mode_does_not_open_the_mic(self):
        with mock.patch("sys.argv", ["quack-listen", "--mode", "pusch"]), mock.patch.object(listen, "run") as run, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                listen.main()
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
