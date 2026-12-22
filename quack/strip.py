"""The on-screen strip (strip/main.swift, built to build/quack-strip): shows what Quack heard before it is sent.

The strip is an extra. When it is not built, does not start or crashes, `ready` is False, nothing is shown and
Quack sends without the hold: a wait you cannot see would only be a delay."""
import json
import os
import subprocess
import threading
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "build" / "quack-strip"


class NoStrip:
    ready = False

    def show(self, state: str, text: str = "", id: int = 0, hold: float = 0.0) -> None:
        pass

    def clicked(self, id: int) -> bool:
        return False

    def stop(self) -> None:
        pass


class Strip(NoStrip):
    def __init__(self, helper: Path = HELPER) -> None:
        self._up = False
        self._clicked = 0
        self.p = subprocess.Popen([str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        os.set_blocking(self.p.stdin.fileno(), False)  # a stuck strip must never hold up the mic
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def ready(self) -> bool:
        return self._up

    def _read(self) -> None:
        for raw in self.p.stdout:
            word, _, rest = raw.decode(errors="replace").strip().partition(" ")
            if word == "ready":
                self._up = True
            elif word == "cancel" and rest.isdigit():
                self._clicked = int(rest)
        self._up = False

    def show(self, state: str, text: str = "", id: int = 0, hold: float = 0.0) -> None:
        if not self._up:
            return
        line = json.dumps({"state": state, "text": text[:2000], "id": id, "hold": hold}) + "\n"
        try:
            os.write(self.p.stdin.fileno(), line.encode())
        except OSError:  # gone, or its pipe is full because it hangs
            self.stop()

    def clicked(self, id: int) -> bool:
        """True when this text was clicked. The id keeps a late click on an old text away from a new one."""
        return self._clicked == id

    def stop(self) -> None:
        self._up = False
        self.p.terminate()


def start(wanted: bool) -> NoStrip:
    if not wanted or not HELPER.exists():
        return NoStrip()
    try:
        return Strip()
    except OSError:
        return NoStrip()
