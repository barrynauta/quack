"""Transcript filters: norm, repeats, made_up, credit lines, echo, plain and decide()."""
import unittest
from unittest import mock

import _env
from quack import listen


class Norm(unittest.TestCase):
    def test_lowercase_no_punctuation_any_script(self):
        self.assertEqual(listen.norm("  Hello, World!  "), "hello world")
        self.assertEqual(listen.norm("Șterge   fișierul."), "șterge fișierul")
        self.assertEqual(listen.norm("Привет, мир"), "привет мир")
        self.assertEqual(listen.norm("snake_case"), "snakecase")
        self.assertEqual(listen.norm("!echo /clear"), "echo clear")


class Repeats(unittest.TestCase):
    def test_looping_phrases(self):
        self.assertTrue(listen.repeats("chapter 9 chapter 9 chapter 9"))
        self.assertTrue(listen.repeats("thank you thank you thank you"))
        self.assertTrue(listen.repeats("no no no"))

    def test_normal_speech(self):
        self.assertFalse(listen.repeats("please run the tests again"))
        self.assertFalse(listen.repeats("no no"))
        self.assertFalse(listen.repeats(""))


class MadeUp(unittest.TestCase):
    def test_whisper_signs(self):
        self.assertTrue(listen.made_up("fine text here now", -0.2, 0.0, 2.6))   # loops compress well
        self.assertTrue(listen.made_up("fine text here now", -1.2, 0.0, 1.2))   # low confidence
        self.assertTrue(listen.made_up("hi", -0.8, 0.0, 1.0))                   # short and unsure
        self.assertTrue(listen.made_up("hi", -0.1, 0.5, 1.0))                   # short and maybe silence
        self.assertTrue(listen.made_up("For more information, visit www.fema.gov.au", -0.1, 0.0, 1.0))
        self.assertTrue(listen.made_up("Sous-titrage ST' 501", -0.1, 0.0, 1.0))
        self.assertTrue(listen.made_up("Спасибо за просмотр", -0.1, 0.0, 1.0))

    def test_real_speech_passes(self):
        self.assertFalse(listen.made_up("please open the pull request", -0.3, 0.05, 1.3))
        self.assertFalse(listen.made_up("yes", -0.2, 0.1, 1.0))

    def test_own_drop_phrases(self):
        with mock.patch.object(listen, "DROP_PHRASES", ["my cat says"]):
            self.assertTrue(listen.made_up("And My Cat Says hello there", -0.1, 0.0, 1.0))


class Echo(unittest.TestCase):
    def setUp(self):
        listen.SPOKEN.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        listen.SPOKEN.unlink(missing_ok=True)

    def test_no_reply_file_is_not_echo(self):
        listen.SPOKEN.unlink(missing_ok=True)
        self.assertFalse(listen.is_echo("anything"))

    def test_part_of_the_reply_is_echo(self):
        listen.SPOKEN.write_text("I merged the branch. Shall I send it? Say go ahead.")
        self.assertTrue(listen.is_echo("Shall I send it"))
        self.assertTrue(listen.is_echo("Go ahead."))
        self.assertTrue(listen.is_echo("I merged the brunch"))  # close enough
        self.assertFalse(listen.is_echo("please stop and run the tests"))


class Plain(unittest.TestCase):
    def test_mode_characters_removed(self):
        with mock.patch.object(listen, "log"):
            self.assertEqual(listen.plain("!rm -rf x"), "rm -rf x")
            self.assertEqual(listen.plain("  /clear"), "clear")
            self.assertEqual(listen.plain("#remember this"), "remember this")
            self.assertEqual(listen.plain("@file.py"), "file.py")
            self.assertEqual(listen.plain("! / # @ yes"), "yes")

    def test_plain_text_unchanged(self):
        self.assertEqual(listen.plain("what is 2/3 of 9?"), "what is 2/3 of 9?")
        self.assertEqual(listen.plain("send it to me@example.org!"), "send it to me@example.org!")


class Decide(unittest.TestCase):
    def setUp(self):
        listen.SPOKEN.parent.mkdir(parents=True, exist_ok=True)
        listen.SPOKEN.write_text("Done. Shall I push the branch? Say go ahead or stop.")

    def tearDown(self):
        listen.SPOKEN.unlink(missing_ok=True)

    def d(self, text, during=False, barge=False, prompt=None):
        return listen.decide(text, during_reply=during, was_barge=barge, prompt=prompt)[0]

    def test_noise_words_are_dropped(self):
        for t in ["", "  ", "Thank you.", "you", "...", "Bye"]:
            self.assertEqual(self.d(t), "drop", t)

    def test_hint_words_are_dropped(self):
        self.assertEqual(self.d("pull request, commit", prompt=listen.DEFAULT_PROMPT), "drop")
        self.assertEqual(self.d("open a pull request for the fix", prompt=listen.DEFAULT_PROMPT), "send")

    def test_own_reply_heard_during_reply_is_dropped(self):
        self.assertEqual(self.d("Shall I push the branch?", during=True), "drop")
        self.assertEqual(self.d("Shall I push the branch?", during=False), "send")

    def test_short_answer_in_the_reply_is_echo_during_reply(self):
        self.assertEqual(self.d("Go ahead.", during=True, barge=True), "drop")
        self.assertEqual(self.d("Go ahead.", during=False), "send")  # after the reply: your answer

    def test_stop_words_always_pass(self):
        self.assertEqual(self.d("Stop.", during=True, barge=True), "send")
        self.assertEqual(self.d("Wait", during=True, barge=True), "send")

    def test_short_barge_in_is_dropped_unless_allowed(self):
        self.assertEqual(self.d("Do-do", during=True, barge=True), "drop")
        self.assertEqual(self.d("Listener lock", during=True, barge=True), "drop")
        self.assertEqual(self.d("please run all the tests", during=True, barge=True), "send")

    def test_switches(self):
        self.assertEqual(self.d("Pause listening."), "pause")
        self.assertEqual(self.d("stop listening"), "pause")
        self.assertEqual(self.d("Resume listening!"), "resume")
        self.assertEqual(self.d("start listening"), "resume")
        self.assertEqual(self.d("Send it."), "send_word")
        self.assertEqual(self.d("submit"), "send_word")

    def test_pause_works_while_a_reply_is_spoken(self):
        self.assertEqual(self.d("pause listening", during=True, barge=True), "pause")


if __name__ == "__main__":
    unittest.main()
