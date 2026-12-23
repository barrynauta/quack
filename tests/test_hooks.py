"""The Claude Code hooks: state.py (busy/idle per session) and speak.py (what is read aloud).
state.py and speak.py's no-op paths run as real processes with a throwaway HOME."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _env
import speak

HOOKS = _env.ROOT / "hooks"


def run(script, *args, env=None, stdin=""):
    home = Path(tempfile.mkdtemp(prefix="quack-hook-"))
    e = {"HOME": str(home), "PATH": "/usr/bin:/bin", "QUACK_CONFIG": str(home / "none.toml")}
    e.update(env or {})
    r = subprocess.run([sys.executable, str(HOOKS / script), *args], env=e, input=stdin,
                       capture_output=True, text=True, timeout=20)
    return home, r


class State(unittest.TestCase):
    def test_writes_busy_and_idle_privately(self):
        home, r = run("state.py", "busy", env={"QUACK_SESSION": "s1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        f = home / ".cache/quack/sessions/s1"
        self.assertEqual(f.read_text(), "busy\n")
        self.assertEqual(stat.S_IMODE(f.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in f.parent.iterdir()], ["s1"])  # no tmp file left

    def test_outside_quack_does_nothing(self):
        home, r = run("state.py", "busy")
        self.assertEqual(r.returncode, 0)
        self.assertFalse((home / ".cache").exists())

    def test_bad_session_names_and_states_are_ignored(self):
        for session, state in [("../x", "busy"), ("a/b", "idle"), ("", "busy"), ("ok", "rm"), ("ok", "")]:
            home, r = run("state.py", state, env={"QUACK_SESSION": session})
            self.assertEqual(r.returncode, 0)
            self.assertFalse((home / ".cache").exists(), (session, state))


class Edges(unittest.TestCase):
    def test_a_source_line_in_the_middle_cuts_nothing(self):
        out = speak.short("Fixed it.\nSource: the work log.\nAnd then the important part.")
        self.assertIn("the important part", out)

    def test_a_closing_sources_list_is_cut(self):
        out = speak.short("Done.\n\nSources:\n- [log](https://x.org/a)\n- https://x.org/b\n")
        self.assertEqual(out, "Done.")

    def test_an_unclosed_code_block_is_not_read(self):
        out = speak.short("Done.\n```python\nprint(1)\n")
        self.assertEqual(out, "Done.")


class SpeakNoOp(unittest.TestCase):
    def test_voice_off_or_outside_quack_speaks_nothing(self):
        msg = '{"last_assistant_message": "hello"}'
        home, r = run("speak.py", env={"QUACK_SESSION": "s1"}, stdin=msg)  # no ~/.config/quack-voice flag
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((home / ".cache/quack/last").exists())

    def test_bad_json_is_ignored(self):
        home = Path(tempfile.mkdtemp(prefix="quack-hook-"))
        (home / ".config").mkdir()
        (home / ".config/quack-voice").touch()
        r = subprocess.run([sys.executable, str(HOOKS / "speak.py")], input="not json",
                           env={"HOME": str(home), "PATH": "/usr/bin:/bin", "QUACK_SESSION": "s1",
                                "QUACK_CONFIG": str(home / "none.toml")},
                           capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((home / ".cache/quack/last").exists())


class Short(unittest.TestCase):
    def test_code_tables_links_and_sources_are_not_read(self):
        text = ("Done. Here is the fix:\n```python\nprint('x')\n```\n| a | b |\n|---|---|\n"
                "See [the PR](https://github.com/x/y/pull/8) or https://example.org/long.\n\nSources: a, b")
        out = speak.short(text)
        self.assertNotIn("print", out)
        self.assertNotIn("|", out)
        self.assertNotIn("http", out)
        self.assertNotIn("Sources", out)
        self.assertIn("the PR", out)

    def test_markdown_marks_are_removed(self):
        self.assertEqual(speak.short("**Bold** and _italic_ and # heading"), "Bold and italic and heading")

    def test_skip_patterns_remove_text_before_speaking(self):
        stamp = r"^\*\*\w{3} \d{1,2} \w{3} \d{4}, [\d:]+ \w+\.\*\*"
        text = "**Mon 21 Dec 2026, 22:40:37 CET.**\n\nQuadrant is in three places."
        self.assertEqual(speak.short(speak.unspoken(text, [stamp])), "Quadrant is in three places.")
        self.assertEqual(speak.unspoken("Keep **Mon 21 Dec 2026, 22:40:37 CET.** mid-line", [stamp]),
                         "Keep **Mon 21 Dec 2026, 22:40:37 CET.** mid-line")  # ^ only at a line start

    def test_skip_takes_several_patterns(self):
        patterns = [r"^\*\*\w{3} \d{1,2} \w{3} \d{4}, [\d:]+ \w+\.\*\*", r"^\S* ?qmd healthy.*$"]
        stamp = "\n\n**Mon 21 Dec 2026, 22:40:37 CET.** Done."
        healthy = "🟢 qmd healthy — 3 collection(s), 100 docs, 200 vectors, MCP up."
        self.assertEqual(speak.short(speak.unspoken(healthy + stamp, patterns)), "Done.")
        self.assertIn("not running", speak.unspoken("🟡 qmd index OK but MCP daemon not running" + stamp, patterns))

    def test_bad_skip_pattern_is_ignored(self):
        self.assertEqual(speak.unspoken("hello", ["(unclosed"]), "hello")

    def test_inline_code(self):
        self.assertIn("todo dot py line 27", speak.short("See `todo.py:27` now."))
        self.assertIn("git status", speak.short("Run `git status` first."))
        self.assertIn("the code on screen", speak.short("Use `a[i] = f(x) + 1` there."))

    def test_long_replies_are_cut_at_a_sentence(self):
        text = "This is a sentence that goes on. " * 40
        out = speak.short(text)
        self.assertLessEqual(len(out), speak.MAX_CHARS + 40)
        self.assertTrue(out.endswith("The rest is on screen."))
        self.assertIn("on. The rest", out)

    def test_empty(self):
        self.assertEqual(speak.short(""), "")
        self.assertEqual(speak.short("```\ncode only\n```"), "")


if __name__ == "__main__":
    unittest.main()
