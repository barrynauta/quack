#!/usr/bin/env python3
"""Claude Code hook: tell the listener whether Claude is busy or waiting for you.

    state.py busy    UserPromptSubmit and PreToolUse: Claude works, voice text must wait
    state.py idle    Stop and SessionStart: Claude waits for the next request

The file is ~/.cache/quack/sessions/<QUACK_SESSION>, one per quack session, so two sessions never clash.
Outside quack (no QUACK_SESSION) it does nothing. bin/quack passes these hooks with claude --settings.
"""
import os
import re
import sys
from pathlib import Path


def main() -> None:
    session = os.environ.get("QUACK_SESSION", "")
    state = sys.argv[1] if len(sys.argv) > 1 else ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", session) or state not in ("busy", "idle"):
        return
    folder = Path.home() / ".cache" / "quack" / "sessions"
    os.umask(0o077)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = folder / f".{session}.tmp"
    tmp.write_text(state + "\n")
    tmp.replace(folder / session)  # never half written


if __name__ == "__main__":
    main()
