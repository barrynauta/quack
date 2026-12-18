"""Imported first by every test: a throwaway HOME and no user config, so tests never read or write the
real ~/.cache/quack or ~/.config/quack, and settings are the defaults."""
import os
import sys
import tempfile
from pathlib import Path

HOME = Path(tempfile.mkdtemp(prefix="quack-test-home-"))
os.environ["HOME"] = str(HOME)
os.environ["QUACK_CONFIG"] = str(HOME / "no-config.toml")
os.environ.pop("QUACK_SESSION", None)
ROOT = Path(__file__).resolve().parent.parent
for p in (str(ROOT), str(ROOT / "quack"), str(ROOT / "hooks")):
    if p not in sys.path:
        sys.path.insert(0, p)
