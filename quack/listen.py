"""Hands-free voice input for Claude Code.

Listens on the microphone, finds where you start and stop talking (webrtcvad), turns the speech into
text with Whisper (mlx-whisper, local on Apple silicon) and types it into the tmux pane that runs
Claude Code. Replies are spoken by the Stop hook hooks/speak.py. Talking while a reply is
spoken stops it (barge-in).

Say "pause listening" to stop sending, "resume listening" to start again.

With [listen] mode = "push" the mic is only heard while you hold a key (push_key), and no voice detector
decides when you start and stop.

The strip (quack/strip.py) shows the text on screen for a moment before it is sent; say "cancel" or click it
to drop the text.

Text is sent only while Claude waits for you: hooks/state.py marks the session busy or idle, and the
screen must show Claude Code's input box, not a permission prompt (Enter there would choose "1. Yes").
What you say meanwhile waits in a queue and goes out together when Claude is ready.
Only one listener uses the mic at a time (a lock file); a second one says so and stops.
"""

import argparse
import collections
import difflib
import fcntl
import os
import signal
import socket
import queue
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import webrtcvad

from quack import config, music as music_app, strip as strip_app

SR = 16000
FRAME_MS = 30
FRAME = SR * FRAME_MS // 1000  # samples per frame
PREROLL = 10  # frames kept from before speech starts (300 ms)
START_FRAMES = 6  # speech frames in a row to start recording (180 ms)
BARGE_FRAMES = round(config.get("listen", "barge_hold_s", 0.45) * 1000 / FRAME_MS)  # the same while a reply is spoken, to resist echo
BARGE_FACTOR = config.get("listen", "barge_factor", 2.5)  # while a reply is spoken, speech must be this much louder than the echo
END_FRAMES = round(config.get("listen", "end_silence_s", 0.8) * 1000 / FRAME_MS)  # silent frames that end a turn
MIN_SPEECH_S = 0.4
MAX_TURN_S = 90
TAIL_S = 0.4  # ignore the room's echo just after a reply stops
LEARN_S = 1.5  # at the start of each reply, learn the echo level from every frame and never barge in
# A barge-in of one or two words is almost always our own voice misheard ("Do-do", "Listener lock"),
# unless it is one of these
BARGE_COMMANDS = {"stop", "wait", "stop it", "stop talking", "hold on", "pause", "enough", "ok stop", "okay stop",
                  "pause listening", "stop listening"}
# Short answers to a question in the reply ("say start when you are ready"). They pass the short barge-in rule,
# but not the echo check: if the reply being spoken contains the same words, the mic may simply have heard
# Claude say them, and a "go ahead" in Claude's voice must never come back as your answer. Say them after
# the reply has finished and they always go through.
SHORT_ANSWERS = {"yes", "no", "yes please", "no thanks", "go", "go ahead", "start", "done", "later", "ok", "okay",
                 "next", "again", "continue"}
SHORT_BARGE_OK = BARGE_COMMANDS | SHORT_ANSWERS
# Claude Code reads a first "!" as bash mode (the rest runs as a shell command, no model, no permission
# prompt), "/" as a slash command, "#" as memory and "@" as a file mention. Speech never needs these.
MODE_CHARS = "!/#@"
SEND_WORDS = {"send", "send it", "submit"}  # press Enter on text that waited and was typed without Enter
CANCEL_WORDS = {"cancel", "cancel that", "cancel it", "never mind", "nevermind", "scratch that"}  # drop unsent text
STRIP_HOLD_S = config.get("listen", "strip_hold_s", 1.5)  # the strip shows your text this long before it is sent
PUSH_KEY = config.get("listen", "push_key", "control+option+space")
PUSH_TAIL = 7  # frames still kept after the key is let go (210 ms): the end of the last word
PUSH_FRAMES_MIN = round(0.3 * 1000 / FRAME_MS)  # a shorter press is a slip, not speech
REPEATS = 3  # a phrase said this many times in a row is Whisper making things up ("chapter 9 chapter 9 ...")
MODEL = config.get("listen", "model", "mlx-community/whisper-large-v3-turbo")
# Words Whisper should expect; biases spelling, not content. This English word list pulls other languages
# towards English or Spanish spelling (Romanian "Opțiunea B" became "Opción AB", "Da" came out in Cyrillic),
# so when another language is forced there is no default prompt: set a short sentence in that language.
DEFAULT_PROMPT = "Claude Code, GitHub, pull request, commit, branch, terminal."


def default_prompt(language: str | None) -> str:
    return config.get("listen", "prompt", DEFAULT_PROMPT if language in (None, "", "en") else "")
SPOKEN = Path.home() / ".cache" / "quack" / "last"
DUCK_MUSIC = config.get("listen", "duck_music", True)
MUSIC_VOLUME = config.get("voice", "music_volume", 0.25)
MUSIC_BACK_S = config.get("listen", "music_back_after_s", 2.0)  # music comes back this long after your turn
KOKORO_SOCK = Path.home() / ".cache" / "quack" / "kokoro.sock"  # resident Kokoro speaker
KOKORO_SPEAKING = Path.home() / ".cache" / "quack" / "speaking"  # exists while Kokoro speaks
KOKORO_PLAYING = Path.home() / ".cache" / "quack" / "playing"  # exists once sound has actually started
SESSIONS = Path.home() / ".cache" / "quack" / "sessions"  # busy or idle per quack session (hooks/state.py)
MIC_LOCK = Path.home() / ".cache" / "quack" / "listener.lock"  # one listener on the mic at a time

# Things Whisper says when it hears only noise
# Lines Whisper learned from video subtitles and "hears" in room noise, with ever new web addresses
# ("For more information, visit www.fema.gov.au"), so an exact list cannot catch them.
# Whisper does this in every language, so a few common outros in other languages are here too
# ("ne vedem la următoarea rețetă", see you at my next recipe, came from room noise once).
CREDIT_LINES = re.compile(r"for more information,? (visit|go to|please)|subtitles? (by|created)|amara\.org"
                          r"|(like and|please) subscribe|transcribed by|translated by|next recipe"
                          r"|untertitel|danke f(ü|ue)rs zuschauen|ondertiteling|ondertiteld door|bedankt voor het kijken"
                          r"|sous-titr|merci d'avoir regard|abonnez-vous|suscr[ií]bete|gracias por ver|subt[ií]tulos"
                          r"|iscriviti|grazie per la visione|sottotitoli|inscreva-se|obrigad[oa] por assistir|legendas"
                          r"|abona[țţt]i-v[ăa]|v[ăa] mul[țţt]umesc pentru vizionare|subtitr[ăa]ri|urm[ăa]toarea re[țţt]et"
                          r"|napisy|subskrybuj|dzi[ęe]kuj[ęe] za obejrzenie|субтитр|подписывайтесь|продолжение следует"
                          r"|спасибо за просмотр", re.I)
# Your own lines to drop, in any language: [listen] drop_phrases = ["...", "..."] (case does not matter)
DROP_PHRASES = [p.lower() for p in config.get("listen", "drop_phrases", []) if isinstance(p, str) and p.strip()]
SHORT_WORDS = 3  # a segment this short is kept only when Whisper is fairly sure of it
SHORT_MIN_LOGPROB = -0.7
SHORT_MAX_NO_SPEECH = 0.3
ECHO_EXTRA_WORDS = 3  # words after a repeated piece of the word list that may still be noise
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "bye", ".", "...", "okay.", "so", "uh", "um",
    "electronically",  # a cough, heard this way several times
}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


def norm(text: str) -> str:
    """Lower case letters, digits and spaces, in any script (Romanian, Cyrillic, ...)."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w ]+|_", "", text.lower())).strip()


class Speaker:
    """Knows whether a reply is being spoken (the Kokoro speaker, or the `say` fallback) and can stop it."""

    def __init__(self) -> None:
        self._checked = 0.0
        self._on = False
        self.stopped_at = 0.0
        self.started_at = 0.0
        self.playing_at = 0.0  # when Kokoro's sound actually started (about 1 s after "speaking" appears)

    def speaking(self) -> bool:
        now = time.monotonic()
        if now - self._checked > 0.2:
            was = self._on
            kokoro = KOKORO_SPEAKING.exists()
            self._on = kokoro or \
                subprocess.run(["pgrep", "-x", "say"], capture_output=True).returncode == 0
            self._checked = now
            if was and not self._on:
                self.stopped_at = now
            if self._on and not was:
                self.started_at = now
                self.playing_at = 0.0
            if self._on and not self.playing_at and (not kokoro or KOKORO_PLAYING.exists()):
                self.playing_at = now  # `say` has no marker: count from its start
        return self._on

    def stop(self) -> None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
                c.settimeout(1)
                c.connect(str(KOKORO_SOCK))
                c.sendall(b'{"cmd": "stop"}\n')
                c.recv(8)
        except OSError:
            pass
        subprocess.run(["pkill", "-x", "say"], capture_output=True)
        self._on = False
        self.stopped_at = time.monotonic()

    def in_tail(self) -> bool:
        return time.monotonic() - self.stopped_at < TAIL_S

    def in_learning(self) -> bool:
        """The first moments of a reply: what the mic hears then is our own voice, so learn its level.
        Kokoro makes the audio first (about 1 s), so the window starts when sound plays, not when the reply
        arrives; until then there is nothing to interrupt."""
        if not self._on:
            return False
        return not self.playing_at or time.monotonic() - self.playing_at < LEARN_S


class Music:
    """Turns the music (Apple Music or Spotify, quack/music.py) down while you talk, like hooks/speak.py does
    while Claude talks. It comes back MUSIC_BACK_S after your turn, so it does not stay low while Claude thinks;
    the spoken reply lowers it again (speak.py), and brings it back when it ends. osascript is slow (about 0.1 s), so it runs in a thread and never holds up the mic."""

    def __init__(self) -> None:
        self.restore_at = 0.0
        self.lowered = False  # this turn asked for the music to go down

    @staticmethod
    def _run(fn) -> None:
        import threading
        threading.Thread(target=fn, daemon=True).start()

    def down(self) -> None:
        self.restore_at = 0.0
        if DUCK_MUSIC and not music_app.SAVED.exists():
            self.lowered = True
            self._run(lambda: music_app.lower(MUSIC_VOLUME))

    def turn_done(self) -> None:
        # lower() runs in a thread and can still be busy after a short "yes": then SAVED is not there yet,
        # so the turn's own request counts too, or the music would stay down
        if self.lowered or music_app.SAVED.exists():
            self.restore_at = time.monotonic() + MUSIC_BACK_S
        self.lowered = False

    def tick(self, speaking: bool, in_turn: bool) -> None:
        if not self.restore_at or time.monotonic() < self.restore_at:
            return
        self.restore_at = 0.0
        if not (speaking or in_turn):  # a reply already speaking (speak.py brings it back) or a new turn: stay down
            self._run(music_app.restore)


def repeats(text: str) -> bool:
    """True when a phrase of one to four words comes REPEATS times or more in a row."""
    words = norm(text).split()
    for n in range(1, 5):
        for i in range(len(words) - n * REPEATS + 1):
            phrase = words[i:i + n]
            if all(words[i + k * n:i + (k + 1) * n] == phrase for k in range(1, REPEATS)):
                return True
    return False


def is_echo(text: str) -> bool:
    """True when the transcript is the reply we just spoke, picked up by the mic."""
    try:
        spoken = norm(SPOKEN.read_text())
    except OSError:
        return False
    heard = norm(text)
    if not heard or not spoken:
        return False
    if heard in spoken:
        return True
    return difflib.SequenceMatcher(None, heard, spoken).find_longest_match().size > 0.6 * len(heard)


RULE = re.compile(r"^\s*[╭╰]?[─━]{10,}[╮╯]?\s*$")  # the horizontal lines above and below Claude Code's input box
PROMPT_LINE = re.compile(r"^\s*(❯|>)(\s|$)")  # the input line: "❯ " (older versions: "│ > " inside a box)
OPTION = re.compile(r"^\s*(❯|>)?\s*\d+\.\s")  # "❯ 1. Yes": a menu, not the input box
DIALOG = re.compile(r"do you want to|\b1\. yes\b|enter to confirm|esc to cancel|\(y/n\)", re.I)
WORKING = re.compile(r"esc to interrupt", re.I)  # shown next to the input box while Claude works
NEAR_BOX = 4  # lines above the input box that still belong to Claude's status (spinner, "esc to interrupt")
STALE_BUSY_S = 3.0  # "busy" but the screen shows an idle box this long: Claude was interrupted (Esc), no Stop hook


def input_box(screen: str) -> tuple[bool, bool]:
    """Read Claude Code's screen (tmux capture-pane). Returns (box, working): box is True when the empty
    or typed-in input box is the last thing on screen, between its two horizontal rules, with no permission
    dialog or menu; working is True when the footer says Claude is still busy ("esc to interrupt").
    When in doubt the answer is False: holding a sentence is better than pressing Enter on "1. Yes"."""
    lines = [l.replace("│", " ").rstrip() for l in screen.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        if not PROMPT_LINE.match(line) or OPTION.match(line):
            continue
        above = next((l for l in reversed(lines[:i]) if l.strip()), "")
        below = lines[i + 1:]
        if not RULE.match(above) or not any(RULE.match(l) for l in below):
            return False, False
        rest = "\n".join(below)
        if DIALOG.search(rest) or any(OPTION.match(l) for l in below):
            return False, False
        # The spinner line with "esc to interrupt" can be drawn just above the box as well as below it.
        status = "\n".join([l for l in lines[:i] if l.strip()][-NEAR_BOX:]) + "\n" + rest
        return True, bool(WORKING.search(status))
    return False, False


class Gate:
    """Decides when text may go to Claude: the session is idle (hooks/state.py) and the screen shows the
    input box. Without a state file (listener started by hand next to Claude) only the screen counts."""

    def __init__(self, target: str, state: Path | None) -> None:
        self.target, self.state = target, state
        self.idle_screen_since = 0.0

    def _state(self) -> str:
        try:
            return self.state.read_text().strip() if self.state else ""
        except OSError:
            return ""

    def _screen(self) -> str:
        r = subprocess.run(["tmux", "capture-pane", "-p", "-t", self.target], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""

    def box_still_there(self) -> bool:
        """A second look just before Enter: a permission prompt can appear between the first read and Enter."""
        box, working = input_box(self._screen())
        return box and not working

    def ready(self) -> bool:
        box, working = input_box(self._screen())
        now = time.monotonic()
        if not box or working:
            self.idle_screen_since = 0.0
            return False
        if not self.idle_screen_since:
            self.idle_screen_since = now
        if self._state() == "busy":
            # Esc stops Claude without the Stop hook, so "busy" can stay behind. A calm input box for a few
            # seconds, with no "esc to interrupt", means Claude waits after all.
            return now - self.idle_screen_since >= STALE_BUSY_S
        return True


def plain(text: str) -> str:
    """Voice text as a plain prompt: no first character that switches Claude Code's input mode."""
    stripped = text.lstrip(MODE_CHARS + " \t")
    if stripped != text.lstrip():
        log(f"(removed a leading {text.lstrip()[0]!r}: voice text is never a command)")
    return stripped


class Sender:
    """Types text into Claude Code with Enter, but only when Gate says Claude waits for input.
    Text said while Claude was busy waits here. When Claude is ready it is typed WITHOUT Enter: by then
    Claude may be asking something new, and an earlier "yes" must not become the answer to that. Press
    Enter, or say "send", once you have heard the question."""

    def __init__(self, target: str | None, dry: bool, state: Path | None, strip=None,
                 hold_s: float = STRIP_HOLD_S) -> None:
        self.target, self.dry = target, dry
        self.strip, self.hold_s = strip or strip_app.NoStrip(), hold_s
        self.pending: list[str] = []  # on the strip, not sent yet
        self.pending_id = 0
        self.send_at = 0.0  # when pending goes; 0: the countdown has not started
        self.gate = Gate(target, state) if target and not dry else None
        self.waiting: list[str] = []
        self.checked = 0.0
        self.held = False
        self.paused = False
        self.typed_without_enter = False

    def submit(self, text: str) -> None:
        """New text from you: show it on the strip for hold_s, then send it (tick). Without a strip it goes
        at once. Text said while Claude is not ready skips the countdown and is held right away: if Claude
        finished during the countdown, an earlier "yes" would go out with Enter as the answer to something new."""
        text = plain(text)
        if not text:
            return
        if self.paused or self.waiting or self.hold_s <= 0 or not self.strip.ready:
            self.release()
            self.send(text)
            return
        self.pending.append(text)
        self.pending_id += 1
        self.send_at = 0.0
        if self.gate and not self.gate.ready():
            self.waiting, self.pending = self.pending, []
            self._hold()

    def release(self) -> bool:
        """Send what the strip shows now. False when it shows nothing."""
        if not self.pending:
            return False
        text, self.pending, self.send_at = " ".join(self.pending), [], 0.0
        self.send(text)
        return True

    def cancel(self) -> bool:
        """'Cancel', or a click on the strip: drop what is not sent yet. False when there is nothing to drop."""
        dropped = self.waiting + self.pending
        if dropped:
            self.waiting, self.pending, self.held, self.send_at = [], [], False, 0.0
            log(f"cancelled: {' '.join(dropped)}")
            self.strip.show("cancelled", " ".join(dropped))
            return True
        if self.typed_without_enter:
            log("(already in the input box, not sent: delete it there)")
            self.strip.show("typed")
            return True
        return False

    def turn_started(self) -> None:
        self.send_at = 0.0
        if self.pending:
            self.strip.show("pending", " ".join(self.pending), self.pending_id)
        else:
            self.strip.show("listening")

    def _hold(self) -> None:
        self.held = True
        log("held: waiting for Claude" + (f" ({len(self.waiting)} waiting)" if len(self.waiting) > 1 else ""))
        self.strip.show("held", " ".join(self.waiting))

    def send(self, text: str) -> None:
        text = plain(text)
        if not text:
            return
        if self.dry or not self.target:
            log(f"(not sent) {text}")
            self.strip.show("sent", text)
            return
        if self.paused:
            log(f"(paused, not sent) {text}")
            return
        if self.typed_without_enter:  # more words after text that waited: they join it on the same line
            text = " " + text
        self.typed_without_enter = False
        self.waiting.append(text)
        if not self.flush():
            self._hold()

    def pause(self) -> None:
        """'Pause listening' also drops what waited: nothing reaches Claude until 'resume listening'."""
        self.paused = True
        dropped = self.waiting + self.pending
        if dropped:
            log(f"(dropped what waited: {' '.join(dropped)})")
        self.waiting, self.pending, self.held, self.send_at = [], [], False, 0.0

    def resume(self) -> None:
        self.paused = False

    def press_enter(self) -> bool:
        """'Send': submit text that waited and was typed without Enter, if the input box is still there."""
        if not self.typed_without_enter or self.dry or not self.target:
            return False
        self.typed_without_enter = False
        if not self.gate.box_still_there():
            log("(not sent: the input box is gone, press Enter yourself)")
            return True
        subprocess.run(["tmux", "send-keys", "-t", self.target, "Enter"], check=False)
        log("sent")
        self.strip.show("sent")
        return True

    def tick(self, in_turn: bool = False, onset: bool = False) -> None:
        """Called for every mic frame: send what the strip has shown long enough, and type what waits once
        Claude is ready (checked every 0.3 s). in_turn: you are talking, so the countdown starts again after
        it. onset: you may just have started, so do not send in this very moment."""
        if self.pending and self.strip.clicked(self.pending_id):
            self.cancel()
        elif self.pending and not in_turn:
            now = time.monotonic()
            if not self.send_at:
                self.send_at = now + self.hold_s
                self.strip.show("pending", " ".join(self.pending), self.pending_id, self.hold_s)
            elif now >= self.send_at and not onset:
                self.release()
        if self.waiting and not self.paused and time.monotonic() - self.checked > 0.3:
            self.flush()

    def flush(self) -> bool:
        self.checked = time.monotonic()
        if self.paused:
            return False
        if not self.waiting or not self.gate.ready():
            return not self.waiting
        text = " ".join(self.waiting)
        held, self.waiting, self.held = self.held, [], False
        subprocess.run(["tmux", "send-keys", "-t", self.target, "-l", text], check=False)
        if held:
            self.typed_without_enter = True
            log(f"typed what waited, not sent yet (press Enter or say 'send'): {text}")
            self.strip.show("typed", text)
            return True
        time.sleep(0.05)
        if not self.gate.box_still_there():
            # Something replaced the input box between the first look and now (a permission prompt):
            # Enter there would choose "1. Yes". Leave the text for you to look at.
            log(f"(typed but not sent: the screen changed, press Enter yourself) {text}")
            self.strip.show("typed", text)
            return True
        subprocess.run(["tmux", "send-keys", "-t", self.target, "Enter"], check=False)
        self.strip.show("sent", text)
        return True


class Transcriber:
    def __init__(self, model: str, language: str | None, prompt: str) -> None:
        import mlx_whisper

        self._w, self.model, self.language, self.prompt = mlx_whisper, model, language, prompt
        log("loading Whisper (the first run downloads about 1.6 GB)")
        self.text(np.zeros(SR, dtype=np.float32))  # warm up, so the first turn is fast

    def text(self, audio: np.ndarray) -> str:
        out = self._w.transcribe(
            audio, path_or_hf_repo=self.model, language=self.language,
            condition_on_previous_text=False, no_speech_threshold=0.6, initial_prompt=self.prompt or None,
        )
        kept = []
        for s in out.get("segments", []):
            text = s["text"].strip()
            if s.get("no_speech_prob", 0) >= 0.6:
                continue
            if made_up(text, s.get("avg_logprob", 0), s.get("no_speech_prob", 0), s.get("compression_ratio", 0)):
                log(f"(dropped, made up by Whisper) {text}")
                continue
            if echoes_prompt(text, self.prompt):
                log(f"(dropped, Whisper repeated its word list) {text}")
                continue
            kept.append(text)
        return " ".join(kept).strip()


def made_up(text: str, logprob: float, no_speech: float, compression: float) -> bool:
    """Whisper's own signs that it made the text up, in any language: looping output compresses well,
    low confidence, a phrase repeated over and over, a short bit it is unsure of (a word or two from room
    noise), or a known video outro."""
    if compression > 2.4 or logprob < -1.0 or repeats(text) or CREDIT_LINES.search(text):
        return True
    if len(norm(text).split()) <= SHORT_WORDS and (logprob < SHORT_MIN_LOGPROB or no_speech > SHORT_MAX_NO_SPEECH):
        return True
    low = text.lower()
    return any(p in low for p in DROP_PHRASES)


def echoes_prompt(text: str, prompt: str | None) -> bool:
    """On noise Whisper may repeat a piece of the word list it was given ("EIRA, GitHub, and the ..."): two or
    more terms next to each other in the list, in its order and with its commas, and at most three other words
    after them. Speech has no commas inside "GitHub pull request", so that is kept."""
    terms = [norm(x).split() for x in (prompt or "").split(",") if norm(x)]
    parts = [norm(x).split() for x in text.split(",") if norm(x)]
    best = 0
    for i, term in enumerate(terms):
        if not parts or term[-len(parts[0]):] != parts[0]:  # it may start halfway a term
            continue
        n = 1
        while i + n < len(terms) and n < len(parts) and parts[n] == terms[i + n]:
            n += 1
        best = max(best, n)
    return best >= 2 and sum(len(p) for p in parts[best:]) <= ECHO_EXTRA_WORDS


class MicBusy(Exception):
    pass


MODIFIERS = {"control": "control", "ctrl": "control", "option": "option", "alt": "option", "opt": "option",
             "shift": "shift", "command": "command", "cmd": "command"}


def push_key(text: str) -> str:
    """The key as the helper wants it: "Ctrl + Alt + Space" becomes "control+option+space". Raises ValueError for a
    key that would take away normal typing: everything but F1 to F20 needs control, option or command."""
    parts = [p.strip().lower() for p in text.split("+")]
    mods, key = parts[:-1], parts[-1]
    if not key or key in MODIFIERS or any(m not in MODIFIERS for m in mods):
        raise ValueError(f"push_key should be like control+option+space, not {text!r}")
    mods = [m for m in ("control", "option", "shift", "command") if m in {MODIFIERS[x] for x in mods}]
    if not re.fullmatch(r"f([1-9]|1\d|20)", key) and not set(mods) & {"control", "option", "command"}:
        raise ValueError(f"push_key {text!r} would take away a key you type with; add control, option or command")
    return "+".join([*mods, key])


class Push:
    """A turn in push-to-talk: everything the mic hears between key down and key up. "down" and "up" travel in the
    same queue as the sound, so a press while Whisper was busy is still heard, in the right order."""

    def __init__(self) -> None:
        self.held = False
        self.turn: list[np.ndarray] = []
        self.tail = 0
        self.wait_up = False  # a turn ended at MAX_TURN_S with the key still down

    @property
    def active(self) -> bool:
        return bool(self.turn)

    def key(self, word: str) -> None:
        self.held = word == "down"
        if not self.held:
            self.wait_up = False

    def frame(self, f: np.ndarray, before) -> str:
        """One frame of sound: "idle", "start", "more" or "end" (then take() has the turn). before: the frames
        from just before the key went down, because you may start talking a moment too early."""
        if not self.turn:
            if not self.held or self.wait_up:
                return "idle"
            self.turn, self.tail = [*before, f], 0
            return "start"
        self.turn.append(f)
        self.tail = 0 if self.held else self.tail + 1
        if len(self.turn) * FRAME >= MAX_TURN_S * SR:
            self.wait_up = self.held
            return "end"
        return "end" if self.tail >= PUSH_TAIL else "more"

    def take(self) -> list[np.ndarray]:
        turn, self.turn = self.turn, []
        return turn


def lock_mic():
    """One listener on the mic at a time: a second quack would hear the same voice and type it twice.
    The lock goes with the process (also when it is killed), so a crash never leaves it behind."""
    MIC_LOCK.parent.mkdir(parents=True, exist_ok=True)
    f = open(MIC_LOCK, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        raise MicBusy(f.read().strip() or "another listener")
    f.truncate(0)
    f.write(f"pid {os.getpid()} in {os.getcwd()}")
    f.flush()
    return f


def frames_from_mic(q: "queue.Queue[np.ndarray]"):
    import sounddevice as sd

    def cb(indata, _n, _t, status):
        if status:
            pass
        q.put(indata[:, 0].copy())

    return sd.InputStream(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME, callback=cb)


AEC_HELPER = Path(__file__).resolve().parent.parent / "build" / "quack-audio"
MIC_QUIET_S = 5  # no frame from the mic for this long: its stream died


class HelperMic:
    """The mic through quack-audio (audio/main.swift): macOS echo cancellation removes the spoken reply
    from what the mic hears, so the listener no longer takes Claude's own voice for yours."""

    def __init__(self, q: "queue.Queue[np.ndarray | None]") -> None:
        self.q = q
        self.p = subprocess.Popen([str(AEC_HELPER)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def start(self) -> None:
        import threading

        first = self.p.stderr.readline().decode().strip()  # "echo cancellation on", or why it failed
        if self.p.poll() is not None or "on" not in first:
            raise OSError(first or "helper stopped")
        log("echo cancellation on (quack-audio)")
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        n = FRAME * 2
        buf = b""
        while chunk := self.p.stdout.read1(4096):
            buf += chunk
            while len(buf) >= n:
                self.q.put(np.frombuffer(buf[:n], dtype=np.int16).copy())
                buf = buf[n:]
        log("quack-audio stopped")

    def stop(self) -> None:
        self.p.terminate()
        try:
            self.p.wait(timeout=3)  # let it remove its socket before a new helper makes one
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()


def frames_from_inject(folder: str, q: "queue.Queue[np.ndarray]") -> None:
    """Demo and test input instead of the microphone: faint room noise in real time, and every .wav file that
    appears in folder is "heard" once, as if spoken into the mic, then deleted. Write the file elsewhere and
    move it in, so a half-written file is never read. Everything after the mic (Whisper, barge-in) is real."""
    import threading

    box = Path(folder)
    box.mkdir(parents=True, exist_ok=True)

    def run() -> None:
        pending = np.zeros(0, dtype=np.int16)
        start, n = time.monotonic(), 0
        while True:
            if len(pending) < FRAME:
                for wav in sorted(box.glob("*.wav")):
                    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(wav), "-f", "s16le", "-ac", "1",
                                          "-ar", str(SR), "-"], capture_output=True).stdout
                    wav.unlink(missing_ok=True)
                    pending = np.concatenate([pending, np.frombuffer(raw, dtype=np.int16)])
                    break
            if len(pending) >= FRAME:
                frame, pending = pending[:FRAME].copy(), pending[FRAME:]
            else:
                frame = (np.random.randn(FRAME) * 3).astype(np.int16)
            q.put(frame)
            n += 1
            time.sleep(max(0.0, start + n * FRAME_MS / 1000 - time.monotonic()))

    threading.Thread(target=run, daemon=True).start()


def decide(text: str, *, during_reply: bool, was_barge: bool, prompt: str | None) -> tuple[str, str]:
    """What to do with one transcript: ("drop", why), ("pause", ""), ("resume", ""), ("send_word", ""),
    ("cancel", "") or ("send", ""). An empty why drops without a log line (silence, Whisper's noise words)."""
    n = norm(text)
    if n in HALLUCINATIONS or not n:
        return "drop", ""
    if prompt and n in norm(prompt):  # Whisper "hears" its own hint words in noise or music
        return "drop", "dropped, Whisper's hint words"
    if during_reply and n not in BARGE_COMMANDS and is_echo(text):
        return "drop", "ignored, my own voice"
    if was_barge and len(n.split()) <= 2 and n not in SHORT_BARGE_OK:
        return "drop", "dropped, short interruption, probably my own voice"
    if n in ("pause listening", "stop listening"):
        return "pause", ""
    if n in ("resume listening", "start listening"):
        return "resume", ""
    if n in SEND_WORDS:
        return "send_word", ""
    if n in CANCEL_WORDS:
        return "cancel", ""
    return "send", ""


def frames_from_file(path: str, q: "queue.Queue[np.ndarray]") -> None:
    """Test input: any audio file, decoded by ffmpeg to 16 kHz mono, then 3 s of silence."""
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", path, "-f", "s16le", "-ac", "1", "-ar", str(SR), "-"],
        capture_output=True, check=True,
    ).stdout
    audio = np.concatenate([np.frombuffer(raw, dtype=np.int16), np.zeros(SR * 3, dtype=np.int16)])
    for i in range(0, len(audio) - FRAME, FRAME):
        q.put(audio[i:i + FRAME])
    q.put(None)


def run(args) -> None:
    vad = webrtcvad.Vad(args.vad)
    speaker = Speaker()
    music = Music()
    uses_mic = not (args.file or args.inject)
    lock = None
    push = key = None
    if args.mode == "push" and not args.file:
        try:
            push, key = Push(), push_key(args.push_key)
        except ValueError as e:
            log(f"push-to-talk: {e}")
            sys.exit(2)
    if uses_mic:
        try:
            lock = lock_mic()
        except MicBusy as e:
            log(f"another quack already listens to the mic ({e}); this one does not listen")
            sys.exit(3)
    session = os.environ.get("QUACK_SESSION", "")
    state = SESSIONS / session if re.fullmatch(r"[A-Za-z0-9_.-]+", session) else None
    strip = strip_app.start(args.strip and not args.file, for_key=bool(push))
    q: "queue.Queue[np.ndarray | str | None]" = queue.Queue()
    if push and (problem := strip.reserve_key(key, q.put)):
        # Never fall back to an open mic: you asked for one that is closed until you press the key.
        log(f"push-to-talk does not work: {problem}")
        strip.stop()
        if lock:
            lock.close()
        sys.exit(2)
    sender = Sender(args.target, args.dry_run, state, strip)
    whisper = Transcriber(args.model, args.language, args.prompt)

    stream = None
    if args.file:
        frames_from_file(args.file, q)
    elif args.inject:
        frames_from_inject(args.inject, q)
        log(f"demo input: .wav files moved into {args.inject} are heard as speech")
    elif args.aec and AEC_HELPER.exists():
        try:
            stream = HelperMic(q)
            stream.start()
        except OSError as e:
            log(f"(no echo cancellation: {e}; plain mic)")
            stream = frames_from_mic(q)
            stream.start()
    else:
        stream = frames_from_mic(q)
        stream.start()

    paused = False
    barged = False  # the turn being recorded started by interrupting a reply
    during_reply = False  # the turn started while a reply was playing or had just ended
    pre = collections.deque(maxlen=PREROLL)
    turn: list[np.ndarray] = []
    run_speech = silent = 0
    echo = 200.0  # running loudness of our own reply coming back through the mic
    log((f"hold {key} to talk" if push else "listening") + (f", sending to tmux pane {args.target}" if args.target else ", dry run"))

    try:
        while True:
            try:
                f = q.get(timeout=MIC_QUIET_S)
            except queue.Empty:
                # The mic sends a frame every 30 ms, even in a silent room. Nothing for seconds means the
                # stream died (sleep, long idle, another audio device): start it again.
                if isinstance(stream, HelperMic):
                    log("(the mic went quiet, restarting echo cancellation)")
                    stream.stop()
                    try:
                        stream = HelperMic(q)
                        stream.start()
                    except OSError as e:
                        log(f"(could not restart echo cancellation: {e}; retrying)")
                continue
            if f is None:
                break
            if isinstance(f, str):  # the push-to-talk key
                push.key(f)
                continue
            rms = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
            speech = vad.is_speech(f.tobytes(), SR)
            talking_back = speaker.speaking()
            in_turn = push.active if push else bool(turn)
            music.tick(talking_back, in_turn)
            sender.tick(in_turn, run_speech > 0)

            if push:
                if not strip.alive:
                    log("push-to-talk stopped working: its helper quit. Start quack again.")
                    break
                step = push.frame(f, [] if talking_back or speaker.in_tail() else list(pre))
                if step == "idle":
                    pre.append(f)
                    continue
                if step == "start":
                    if talking_back:
                        speaker.stop()
                        log("(interrupted the reply)")
                    music.down()
                    if not paused:
                        sender.turn_started()
                if step != "end":
                    continue
                turn = push.take()
            elif not turn:
                pre.append(f)
                if speaker.in_tail() and not talking_back:
                    run_speech = 0
                    continue
                if speaker.in_learning():
                    # Start of a reply: everything the mic hears is our own voice. Learn it quickly and
                    # unconditionally, or the rule below never learns the echo and the reply stops itself.
                    echo = max(echo, 0.8 * echo + 0.2 * rms)
                    run_speech = 0
                    continue
                loud = rms > echo * BARGE_FACTOR if talking_back else True
                # Learn the echo level only from frames that are not a barge-in candidate. Before, your own
                # voice raised the echo estimate within a few frames, so even shouting never stayed
                # 2.5x louder for the 300 ms needed and the reply could not be interrupted.
                if talking_back and not (speech and loud):
                    echo = 0.95 * echo + 0.05 * rms
                run_speech = run_speech + 1 if (speech and loud) else 0
                if run_speech >= (BARGE_FRAMES if talking_back else START_FRAMES):
                    if talking_back and args.barge_in:
                        speaker.stop()
                        log("(interrupted the reply)")
                        barged = True
                    elif talking_back:
                        run_speech = 0
                        continue
                    turn, silent = list(pre), 0
                    during_reply = talking_back or speaker.in_tail()  # only then can the mic hear our own voice
                    music.down()
                    if not paused:
                        sender.turn_started()
                continue

            if not push:
                turn.append(f)
                silent = 0 if speech else silent + 1
                if silent < END_FRAMES and len(turn) * FRAME < MAX_TURN_S * SR:
                    continue

            audio = np.concatenate(turn).astype(np.float32) / 32768.0
            # a turn without the frames that are always in it: before you started and after you stopped
            spoken_s = len(audio) / SR - (PUSH_TAIL if push else END_FRAMES) * FRAME_MS / 1000
            turn, run_speech = [], 0
            music.turn_done()
            was_barge, barged = barged, False
            slip = spoken_s - len(pre) * FRAME_MS / 1000 < PUSH_FRAMES_MIN * FRAME_MS / 1000 if push else spoken_s < MIN_SPEECH_S
            pre.clear()
            if slip:
                if not sender.pending:
                    strip.show("hide")
                continue
            if not (paused or sender.pending):
                strip.show("transcribing")
            text = whisper.text(audio)
            if not args.file and not push:  # drop what queued up while Whisper ran, except the newest 300 ms
                while q.qsize() > PREROLL:
                    q.get_nowait()
            action, why = decide(text, during_reply=during_reply, was_barge=was_barge, prompt=args.prompt)
            if action == "drop":
                if why:
                    log(f"({why}) {text}")
                if not sender.pending:
                    strip.show("hide")
                continue
            if action == "pause":
                paused = True
                sender.pause()
                strip.show("hide")
                log("paused; say 'resume listening'")
                continue
            if action == "resume":
                paused = False
                sender.resume()
                strip.show("hide")
                log("listening again")
                continue
            if paused:
                continue
            if action == "send_word" and (sender.release() or sender.press_enter()):
                continue
            if action == "cancel" and sender.cancel():
                continue
            log(f"you: {text}")
            sender.submit(text)

    finally:
        strip.stop()
        if stream:
            stream.stop()
        if lock:
            lock.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", help="tmux pane running Claude Code, e.g. %%3")
    p.add_argument("--language", default=config.get("listen", "language", "") or None,
                   help="force a language, e.g. en, nl or ro (default: detect)")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--prompt", default=None,
                   help="words Whisper should expect, best a short sentence in your language ('' for none)")
    p.add_argument("--mode", default=config.get("listen", "mode", "open"), help="open: the mic listens all the time; push: only while you hold --push-key")
    p.add_argument("--push-key", default=PUSH_KEY, help="the key for --mode push, e.g. control+option+space or f13")
    p.add_argument("--vad", type=int, default=config.get("listen", "vad", 3), choices=[0, 1, 2, 3], help="webrtcvad aggressiveness")
    p.add_argument("--no-barge-in", dest="barge_in", action="store_false", default=config.get("listen", "barge_in", True),
                   help="do not listen while a reply is spoken (use with speakers if echo is a problem)")
    p.add_argument("--no-aec", dest="aec", action="store_false", default=config.get("listen", "echo_cancellation", True),
                   help="plain mic, without the echo-cancelling helper build/quack-audio")
    p.add_argument("--no-strip", dest="strip", action="store_false", default=config.get("listen", "strip", True),
                   help="no on-screen strip, and send at once")
    p.add_argument("--dry-run", action="store_true", help="print what would be sent")
    p.add_argument("--file", help="test with an audio file instead of the microphone")
    p.add_argument("--inject", metavar="FOLDER",
                   help="demo and test input: no microphone; .wav files moved into FOLDER are heard as speech")
    args = p.parse_args()
    if args.mode not in ("open", "push"):  # a typo must not open the mic
        p.error(f'mode should be "open" or "push", not {args.mode!r}')
    if args.prompt is None:
        args.prompt = default_prompt(args.language)
    # The tmux pane closing (terminal closed) sends SIGHUP: leave through the finally blocks, so the
    # echo cancellation helper stops and the mic is free.
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda *_: sys.exit(0))
    try:
        run(args)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
