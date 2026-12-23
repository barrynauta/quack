"""Quack settings: ~/.config/quack/config.toml, or the file QUACK_CONFIG names.

Every setting is optional; see config.example.toml for all of them and their defaults. A command-line option
wins over an environment variable, which wins over this file, which wins over the default.

The Stop hook runs on the macOS system Python (3.9, no tomllib), so this file also reads the simple subset
Quack needs by itself: [sections], key = "string", number, true or false, ["one", "line", "lists"], # comments.
Kept free of other imports, so the hook and the Kokoro speaker can load it from their own Pythons.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

PATH = Path(os.environ.get("QUACK_CONFIG") or Path.home() / ".config" / "quack" / "config.toml")


def _value(raw: str):
    raw = raw.strip()
    if raw[:1] == "[":  # a list of strings on one line: ["a", "b"]
        item = r'"(?:[^"\\]|\\.)*"|\'[^\']*\''
        body = re.match(rf"\[((?:\s*(?:{item})\s*,?)*)\s*\]", raw)
        if not body:
            raise ValueError(f"expected a list of strings: {raw}")
        return [m[1:-1].replace("\\\"", "\"") for m in re.findall(item, body.group(1))]
    if raw[:1] in "\"'":
        q = raw[0]
        end = raw.index(q, 1)
        return raw[1:end].replace("\\\"", "\"")
    raw = raw.split("#", 1)[0].strip()
    if raw in ("true", "false"):
        return raw == "true"
    return float(raw) if re.search(r"[.eE]", raw) else int(raw)


def _parse(text: str) -> dict:
    data: dict = {}
    section = data
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[([A-Za-z0-9_-]+)\]\s*(#.*)?", line)
        if m:
            section = data.setdefault(m.group(1), {})
            continue
        key, sep, raw = line.partition("=")
        if not sep:
            raise ValueError(f"line {n}: expected key = value")
        section[key.strip()] = _value(raw)
    return data


def load() -> dict:
    try:
        text = PATH.read_text()
    except OSError:
        return {}
    try:
        try:
            import tomllib
            return tomllib.loads(text)
        except ImportError:
            return _parse(text)
    except Exception as e:  # a broken file must not stop Quack: use the defaults and say why
        print(f"quack: ignoring {PATH}: {e}", file=sys.stderr)
        return {}


_DATA = load()


def get(section: str, key: str, default, env: str | None = None):
    """The setting from the environment variable env, else the config file, else default (same type)."""
    if env and os.environ.get(env):
        raw = os.environ[env]
        return type(default)(raw) if not isinstance(default, bool) else raw.lower() in ("1", "true", "yes")
    value = _DATA.get(section, {}).get(key, default)
    if default is not None and not isinstance(value, type(default)):
        if isinstance(default, float) and isinstance(value, int):
            return float(value)
        print(f"quack: {section}.{key} should be like {default!r}; using that", file=sys.stderr)
        return default
    return value


def has(section: str, key: str) -> bool:
    """True when the config file sets this key (to tell "not set" from "set to the default")."""
    return key in _DATA.get(section, {})


def pane_percent() -> int:
    """[listen] pane_percent: the voice pane's share of the window height, kept at 10 to 80 so both panes stay usable."""
    return min(80, max(10, get("listen", "pane_percent", 33)))


if __name__ == "__main__":  # bin/quack asks for it from bash
    print(pane_percent())
