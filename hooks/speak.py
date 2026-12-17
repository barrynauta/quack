#!/usr/bin/env python3
"""Claude Code Stop hook: read Claude's last reply aloud while ~/.config/quack-voice exists.
Speaks a short version (no markdown, tables, code or links), lowers Apple Music while it talks,
and a new reply cuts off the one still speaking. Toggle: quack-voice on|off.
The voice is Kokoro af_heart through the resident speaker quack/kokoro_speaker.py, started here on demand;
macOS say is the fallback."""
import json, os, re, socket, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "quack"))
import config  # noqa: E402  quack/config.py

FLAG = Path.home() / ".config" / "quack-voice"
STATE = Path.home() / ".cache" / "quack"
MAX_CHARS = config.get("voice", "max_chars", 450)  # longer replies end with "The rest is on screen."
DUCK = config.get("voice", "music_volume", 0.25)  # music volume while speaking, as a share of the current volume
KOKORO_PY = Path.home() / ".venvs" / "kokoro" / "bin" / "python"
KOKORO_SPEAKER = Path(__file__).resolve().parent.parent / "quack" / "kokoro_speaker.py"
SOCK = STATE / "kokoro.sock"
SPEAKING = STATE / "speaking"
ENGINE = config.get("voice", "engine", "kokoro")  # "say": always the macOS voice, for languages Kokoro lacks
VOICE = config.get("voice", "say_voice", "Ava (Premium)")  # macOS say, used when Kokoro is missing


def short(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    lines = [l for l in text.splitlines() if not l.lstrip().startswith("|")]
    text = "\n".join(lines)
    text = re.split(r"\n\s*Sources?:", text)[0]
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+|`[^`]*`", " ", text)
    text = re.sub(r"[*_#>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return (cut[: end + 1] if end > 100 else cut) + " " + config.get("voice", "cut_text", "The rest is on screen.")


def osa(script: str) -> str:
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True).stdout.strip()


def kokoro(msg: dict) -> bool:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(3)
            c.connect(str(SOCK))
            c.sendall((json.dumps(msg) + "\n").encode())
            return c.makefile().readline().strip() == "ok"
    except OSError:
        return False


def kokoro_say(text: str) -> bool:
    """Speak with the resident Kokoro speaker; start it when it is not running (about 5 s the first time)."""
    if kokoro({"cmd": "say", "text": text}):
        return True
    if not (KOKORO_PY.exists() and KOKORO_SPEAKER.exists()):
        return False
    log = open(STATE / "kokoro.log", "a")
    subprocess.Popen([str(KOKORO_PY), str(KOKORO_SPEAKER)], stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(60):
        time.sleep(0.25)
        if kokoro({"cmd": "say", "text": text}):
            return True
    return False


def main() -> None:
    if not FLAG.exists():
        return
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return
    text = short(data.get("last_assistant_message") or "")
    if not text:
        return
    if os.fork():  # return to Claude Code at once; speak in the background
        return
    os.setsid()
    STATE.mkdir(parents=True, exist_ok=True)
    subprocess.run(["pkill", "-x", "say"], capture_output=True)
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "pid").write_text(str(os.getpid()))
    (STATE / "last").write_text(text)  # the listener uses it to ignore its own echo
    saved = STATE / "music-volume"
    playing = osa('if application "Music" is running then tell application "Music" to get player state as string') == "playing"
    if playing and not saved.exists():
        vol = osa('tell application "Music" to get sound volume')
        if vol.isdigit():
            saved.write_text(vol)
            osa(f'tell application "Music" to set sound volume to {int(int(vol) * DUCK)}')
    if ENGINE != "say" and kokoro_say(text):
        time.sleep(0.5)
        end = time.monotonic() + 300
        while SPEAKING.exists() and time.monotonic() < end:
            time.sleep(0.2)
    else:
        subprocess.run(["say", "-v", VOICE, text])
    if (STATE / "pid").read_text() == str(os.getpid()) and saved.exists():
        osa(f'tell application "Music" to set sound volume to {saved.read_text().strip()}')
        saved.unlink()


if __name__ == "__main__":
    main()
