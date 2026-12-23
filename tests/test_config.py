"""quack/config.py: the small TOML reader, defaults, types and environment overrides."""
import os
import subprocess
import unittest
from unittest import mock

import _env
from quack import config


class Parse(unittest.TestCase):
    def test_fallback_parser(self):
        data = config._parse('''
# comment
[listen]
model = "mlx-community/whisper-small"  # trailing comment
barge_factor = 3.0
end_silence_s = 1
duck_music = false
drop_phrases = ["one", 'two', "with \\"quote\\""]
[voice]
engine = 'say'
''')
        self.assertEqual(data["listen"]["model"], "mlx-community/whisper-small")
        self.assertEqual(data["listen"]["barge_factor"], 3.0)
        self.assertEqual(data["listen"]["end_silence_s"], 1)
        self.assertIs(data["listen"]["duck_music"], False)
        self.assertEqual(data["listen"]["drop_phrases"], ["one", "two", 'with "quote"'])
        self.assertEqual(data["voice"]["engine"], "say")

    def test_bad_lines_raise(self):
        for bad in ["just words", "x = [1, 2]", "x = maybe"]:
            with self.assertRaises(ValueError):
                config._parse(bad)


class Get(unittest.TestCase):
    def test_defaults_types_and_env(self):
        with mock.patch.object(config, "_DATA", {"voice": {"speed": 1, "max_chars": "lots", "engine": "say"}}):
            self.assertEqual(config.get("voice", "speed", 1.0), 1.0)           # int accepted for a float
            self.assertIsInstance(config.get("voice", "speed", 1.0), float)
            with mock.patch("sys.stderr"):
                self.assertEqual(config.get("voice", "max_chars", 450), 450)  # wrong type: the default
            self.assertEqual(config.get("voice", "engine", "kokoro"), "say")
            self.assertEqual(config.get("voice", "missing", "x"), "x")
            self.assertTrue(config.has("voice", "engine"))
            self.assertFalse(config.has("voice", "missing"))
            with mock.patch.dict(os.environ, {"QUACK_SPEED": "1.4", "QUACK_ON": "yes"}):
                self.assertEqual(config.get("voice", "speed", 1.0, env="QUACK_SPEED"), 1.4)
                self.assertTrue(config.get("voice", "on", False, env="QUACK_ON"))

    def test_pane_percent(self):
        for value, expected in [(None, 33), (20, 20), (5, 10), (95, 80), ("half", 33)]:
            data = {} if value is None else {"listen": {"pane_percent": value}}
            with mock.patch.object(config, "_DATA", data), mock.patch("sys.stderr"):
                self.assertEqual(config.pane_percent(), expected)

    def test_bin_quack_reads_pane_percent_with_the_system_python(self):
        path = _env.HOME / "pane.toml"
        path.write_text("[listen]\npane_percent = 25  # smaller\n")
        out = subprocess.run(["/usr/bin/python3", str(_env.ROOT / "quack" / "config.py")], text=True,
                             capture_output=True, env={**os.environ, "QUACK_CONFIG": str(path)})
        self.assertEqual(out.stdout, "25\n", out.stderr)

    def test_broken_file_falls_back_to_defaults(self):
        path = _env.HOME / "broken.toml"
        path.write_text("[listen\nmodel = ")
        with mock.patch.object(config, "PATH", path), mock.patch("sys.stderr"):
            self.assertEqual(config.load(), {})

    def test_missing_file_is_empty(self):
        with mock.patch.object(config, "PATH", _env.HOME / "nope.toml"):
            self.assertEqual(config.load(), {})


if __name__ == "__main__":
    unittest.main()
