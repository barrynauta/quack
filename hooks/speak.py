#!/usr/bin/env python3
"""Claude Code Stop hook: read Claude's last reply aloud while ~/.config/quack-voice exists.
Only in a quack session: bin/quack passes this hook with claude --settings hooks/settings.json and sets
QUACK_SESSION, so other Claude Code sessions on the Mac (desktop app, scheduled runs) stay quiet.
Speaks a short version (no markdown, tables, code or links), lowers Apple Music or Spotify while it talks,
and a new reply cuts off the one still speaking. Toggle: quack-voice on|off.
The voice is Kokoro af_heart through the resident speaker quack/kokoro_speaker.py, started here on demand;
macOS say is the fallback."""
import json, os, re, socket, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "quack"))
import config  # noqa: E402  quack/config.py
import music  # noqa: E402  quack/music.py: Apple Music and Spotify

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
SKIP = config.get("voice", "skip", [])  # regular expressions: text that matches is shown but never spoken


def spoken_code(m: "re.Match[str]") -> str:
    """Inline code inside a sentence: say short names (done, todo.py, git status) instead of leaving a hole;
    anything with brackets or operators becomes "the code on screen"."""
    code = re.sub(r"^(\S+\.\w+):(\d+)$", r"\1 line \2", m.group(1).strip())  # todo.py:27
    if re.fullmatch(r"[\w][\w .\-/]{0,39}", code) and len(code.split()) <= 4:
        code = re.sub(r"(?<=\w)\.(?=\w)", " dot ", code)
        return " " + code.replace("_", " ").replace("/", " slash ") + " "
    return " the code on screen "


def unspoken(text: str, patterns: list) -> str:
    """Remove each match of the configured skip patterns (multiline: ^ and $ match per line).
    A pattern that is not a valid regular expression is reported and ignored."""
    for pattern in patterns:
        try:
            text = re.sub(pattern, " ", text, flags=re.M)
        except (re.error, TypeError) as e:
            print(f"quack: voice.skip pattern {pattern!r} ignored: {e}", file=sys.stderr)
    return text


def without_sources(text: str) -> str:
    """Cut a closing "Sources:" part: the line itself and only list items or links after it. A "Source:" line
    in the middle of a reply, with more text after it, is not a closing part: nothing is cut."""
    m = re.search(r"\n\s*Sources?:", text)
    if not m:
        return text
    after = text[m.end():].splitlines()[1:]
    ref = re.compile(r"\s*([-*+]|\d+[.)]|\[)|.*https?://")
    if all(not l.strip() or ref.match(l) for l in after):
        return text[:m.start()]
    return text


def short(text: str) -> str:
    text = unspoken(text, SKIP)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"```.*", " ", text, flags=re.S)  # a code block that is never closed runs to the end
    lines = [l for l in text.splitlines() if not l.lstrip().startswith("|")]
    text = "\n".join(lines)
    text = without_sources(text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"`([^`]*)`", spoken_code, text)
    text = re.sub(r"[*_#>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([.,;:!?])", r"\1", text)
    if len(text) <= MAX_CHARS:
        return text
    cut = text[:MAX_CHARS]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return (cut[: end + 1] if end > 100 else cut) + " " + config.get("voice", "cut_text", "The rest is on screen.")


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
    if not FLAG.exists() or not os.environ.get("QUACK_SESSION"):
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
    os.umask(0o077)  # last holds the text of Claude's reply: readable by you only
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.run(["pkill", "-x", "say"], capture_output=True)
    (STATE / "pid").write_text(str(os.getpid()))
    (STATE / "last").write_text(text)  # the listener uses it to ignore its own echo
    music.lower(DUCK)
    if ENGINE != "say" and kokoro_say(text):
        time.sleep(0.5)
        end = time.monotonic() + 300
        while SPEAKING.exists() and time.monotonic() < end:
            time.sleep(0.2)
    else:
        # Text through stdin, not as an argument: a reply that starts with "- " would be read as an option
        subprocess.run(["say", "-v", VOICE, "-f", "-"], input=text.encode())
    if (STATE / "pid").read_text() == str(os.getpid()):
        music.restore()


if __name__ == "__main__":
    main()
