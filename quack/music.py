"""Turn the music down while someone talks, and back up after: Apple Music and Spotify.

Shared by hooks/speak.py (while Claude talks) and the listener (while you talk). Whoever lowers the music first
saves "<app> <volume>" in SAVED; whoever restores it removes the file, so the volume is never saved twice.
Standard library only: the hook runs on the macOS system Python 3.9.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

SAVED = Path.home() / ".cache" / "quack" / "music-volume"
# App name for AppleScript, and its process name. Only a running app is asked anything: telling an app that is
# not installed makes macOS ask "Where is Spotify?".
APPS = (("Music", "Music"), ("Spotify", "Spotify"))


def osa(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True).stdout.strip()


def _running(process: str) -> bool:
    return subprocess.run(["pgrep", "-x", process], capture_output=True).returncode == 0


def playing_app() -> str | None:
    for app, process in APPS:
        if _running(process) and osa(f'tell application "{app}" to get player state as string') == "playing":
            return app
    return None


def lower(share: float) -> bool:
    """Lower the playing app to share of its volume. False when nothing plays or it is already lowered."""
    if SAVED.exists():
        return False
    app = playing_app()
    if not app:
        return False
    vol = osa(f'tell application "{app}" to get sound volume')
    if not vol.isdigit() or SAVED.exists():
        return False
    SAVED.parent.mkdir(parents=True, exist_ok=True)
    SAVED.write_text(f"{app} {vol}")
    osa(f'tell application "{app}" to set sound volume to {int(int(vol) * share)}')
    return True


def restore() -> None:
    try:
        parts = SAVED.read_text().split()
    except OSError:
        return
    SAVED.unlink(missing_ok=True)
    if len(parts) == 1:  # written by an older version: Apple Music
        parts = ["Music", parts[0]]
    if len(parts) == 2 and parts[1].isdigit() and parts[0] in dict(APPS):
        osa(f'tell application "{parts[0]}" to set sound volume to {parts[1]}')
