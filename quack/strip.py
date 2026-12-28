"""The on-screen strip (strip/main.swift, built to build/quack-strip): shows what Quack heard before it is sent.
The same helper tells when the push-to-talk key goes down and up.

The strip is an extra. When it is not built, does not start or crashes, `ready` is False, nothing is shown and
Quack sends without the hold: a wait you cannot see would only be a delay."""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

HELPER = Path(__file__).resolve().parent.parent / "build" / "quack-strip"


class NoStrip:
    ready = False
    alive = False

    def show(self, state: str, text: str = "", id: int = 0, hold: float = 0.0) -> None:
        pass

    def clicked(self, id: int) -> bool:
        return False

    def reserve_key(self, key: str, on_key) -> str:
        """Ask for the push-to-talk key; on_key gets "down" and "up". Returns "", or why it is not possible."""
        return "the helper build/quack-strip is not there"

    def stop(self) -> None:
        pass


class Strip(NoStrip):
    def __init__(self, helper: Path = HELPER, visible: bool = True) -> None:
        self._up = False
        self.visible = visible  # False: only here for the push-to-talk key
        self._key = ""  # the helper's answer to reserve_key
        self._on_key = None
        self._clicked = 0
        self.p = subprocess.Popen([str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        os.set_blocking(self.p.stdin.fileno(), False)  # a stuck strip must never hold up the mic
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def ready(self) -> bool:
        return self._up and self.visible

    @property
    def alive(self) -> bool:
        return self._up

    def _read(self) -> None:
        for raw in self.p.stdout:
            word, _, rest = raw.decode(errors="replace").strip().partition(" ")
            if word == "ready":
                self._up = True
            elif word == "cancel" and rest.isdigit():
                self._clicked = int(rest)
            elif word == "hotkey":
                self._key = rest
            elif word in ("down", "up") and self._on_key:
                self._on_key(word)
        self._up = False
        if self._on_key:
            self._on_key("up")  # a helper that quits while the key is down must not leave the mic listening

    def show(self, state: str, text: str = "", id: int = 0, hold: float = 0.0) -> None:
        if not self.visible:
            return
        self._write(state, text, id, hold)

    def _write(self, state: str, text: str = "", id: int = 0, hold: float = 0.0) -> None:
        if not self._up:
            return
        line = json.dumps({"state": state, "text": text[:2000], "id": id, "hold": hold}) + "\n"
        try:
            os.write(self.p.stdin.fileno(), line.encode())
        except OSError:  # gone, or its pipe is full because it hangs
            self.stop()

    def reserve_key(self, key: str, on_key) -> str:
        def wait(check) -> bool:
            end = time.monotonic() + 5
            while not check() and self.p.poll() is None and time.monotonic() < end:
                time.sleep(0.02)
            return bool(check())

        if not wait(lambda: self._up):
            return "the helper build/quack-strip did not start"
        self._on_key = on_key
        self._write("hotkey", key)
        if not wait(lambda: self._key):
            return "the helper build/quack-strip is too old; start quack again to build it"
        return {"ok": "", "taken": f"{key} is used by another app or refused by macOS"}.get(self._key, f"{key} is not a key Quack knows")

    def clicked(self, id: int) -> bool:
        """True when this text was clicked. The id keeps a late click on an old text away from a new one."""
        return self._clicked == id

    def stop(self) -> None:
        self._up = False
        self.p.terminate()


def start(wanted: bool, for_key: bool = False) -> NoStrip:
    if not (wanted or for_key) or not HELPER.exists():
        return NoStrip()
    try:
        return Strip(HELPER, visible=wanted)
    except OSError:
        return NoStrip()
