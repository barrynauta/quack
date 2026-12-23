"""Transcriber.text keeps real speech and drops Whisper's made-up segments (fake Whisper, no model)."""
import unittest
from unittest import mock

import numpy as np

import _env
from quack import listen


def seg(text, logprob=-0.2, no_speech=0.05, compression=1.3):
    return {"text": f" {text} ", "avg_logprob": logprob, "no_speech_prob": no_speech, "compression_ratio": compression}


class FakeWhisper:
    def __init__(self, segments):
        self.segments, self.calls = segments, []

    def transcribe(self, audio, **kw):
        self.calls.append(kw)
        return {"segments": self.segments}


def transcriber(segments, prompt=""):
    t = object.__new__(listen.Transcriber)
    t._w, t.model, t.language, t.prompt = FakeWhisper(segments), "m", None, prompt
    return t


class Text(unittest.TestCase):
    def test_keeps_speech_drops_made_up(self):
        t = transcriber([seg("Please open the pull request."), seg("Thanks for watching!", no_speech=0.7),
                         seg("chapter 9 chapter 9 chapter 9"), seg("Subtitles by the Amara.org community"),
                         seg("and run the tests")])
        with mock.patch.object(listen, "log"):
            self.assertEqual(t.text(np.zeros(16000, dtype=np.float32)), "Please open the pull request. and run the tests")

    def test_passes_prompt_and_settings(self):
        t = transcriber([seg("hello there friend")], prompt="Claude Code")
        t.text(np.zeros(16000, dtype=np.float32))
        kw = t._w.calls[0]
        self.assertEqual(kw["initial_prompt"], "Claude Code")
        self.assertFalse(kw["condition_on_previous_text"])

    def test_drops_its_own_word_list(self):
        words = "Claude Code, to-do board, qmd, knowledge base, Simpl, EIRA, GitHub, pull request."
        noise = ["EIRA, GitHub, and the !", "EIRA, GitHub, and the riet.", "base, Simpl, EIRA, GitHub, pull request.", words]
        speech = ["Merge the pull request on GitHub.", "GitHub pull request 32 has conflicts.", "EIRA.",
                  "Is EIRA on GitHub?", "Simpl, and then GitHub.", "GitHub, EIRA.",
                  "Simpl, EIRA, those are the two projects I want to talk about."]
        t = transcriber([seg(x) for x in noise + speech], prompt=words)
        with mock.patch.object(listen, "log"):
            self.assertEqual(t.text(np.zeros(16000, dtype=np.float32)), " ".join(speech))
        self.assertFalse(listen.echoes_prompt("EIRA, GitHub", ""))

    def test_nothing_heard(self):
        self.assertEqual(transcriber([]).text(np.zeros(160, dtype=np.float32)), "")


class DefaultPrompt(unittest.TestCase):
    def test_english_only(self):
        self.assertEqual(listen.default_prompt(None), listen.DEFAULT_PROMPT)
        self.assertEqual(listen.default_prompt("en"), listen.DEFAULT_PROMPT)
        self.assertEqual(listen.default_prompt("ro"), "")


if __name__ == "__main__":
    unittest.main()


class MusicComesBack(unittest.TestCase):
    """A short "yes" can end before lower() has written its file; the music must still come back."""

    def test_a_short_turn_still_brings_the_music_back(self):
        m = listen.Music()
        with mock.patch.object(listen, "DUCK_MUSIC", True), \
             mock.patch.object(listen.music_app, "SAVED") as saved, \
             mock.patch.object(listen.Music, "_run", staticmethod(lambda fn: None)):
            saved.exists.return_value = False  # lower() has not written it yet
            m.down()
            m.turn_done()
        self.assertGreater(m.restore_at, 0)
        self.assertFalse(m.lowered)
