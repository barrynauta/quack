"""Hands-free voice input for Claude Code.

Listens on the microphone, finds where you start and stop talking (webrtcvad), turns the speech into
text with Whisper (mlx-whisper, local on Apple silicon) and types it into the tmux pane that runs
Claude Code. Replies are spoken by the Stop hook hooks/speak.py. Talking while a reply is
spoken stops it (barge-in).

Say "pause listening" to stop sending, "resume listening" to start again.
"""

import argparse
import socket
import collections
import difflib
import queue
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import webrtcvad

from quack import config, music as music_app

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
SHORT_BARGE_OK = {"stop", "wait", "stop it", "stop talking", "hold on", "pause", "enough", "ok stop", "okay stop",
                  "pause listening", "stop listening",
                  # short answers to a question in the reply ("say start when you are ready"): the reply contains
                  # the word, so without this list they looked like our own voice and were dropped
                  "yes", "no", "yes please", "no thanks", "go", "go ahead", "start", "done", "later", "ok", "okay",
                  "next", "again", "continue"}
REPEATS = 3  # a phrase said this many times in a row is Whisper making things up ("chapter 9 chapter 9 ...")
MODEL = config.get("listen", "model", "mlx-community/whisper-large-v3-turbo")
# Words Whisper should expect; biases spelling, not content
PROMPT = config.get("listen", "prompt", "Claude Code, GitHub, pull request, commit, branch, terminal.")
SPOKEN = Path.home() / ".cache" / "quack" / "last"
DUCK_MUSIC = config.get("listen", "duck_music", True)
MUSIC_VOLUME = config.get("voice", "music_volume", 0.25)
MUSIC_BACK_S = config.get("listen", "music_back_after_s", 2.0)  # music comes back this long after your turn
KOKORO_SOCK = Path.home() / ".cache" / "quack" / "kokoro.sock"  # resident Kokoro speaker
KOKORO_SPEAKING = Path.home() / ".cache" / "quack" / "speaking"  # exists while Kokoro speaks
KOKORO_PLAYING = Path.home() / ".cache" / "quack" / "playing"  # exists once sound has actually started

# Things Whisper says when it hears only noise
# Lines Whisper learned from video subtitles and "hears" in room noise, with ever new web addresses
# ("For more information, visit www.fema.gov.au"), so an exact list cannot catch them.
CREDIT_LINES = re.compile(r"for more information,? (visit|go to|please)|subtitles? (by|created)|amara\.org"
                          r"|(like and|please) subscribe|transcribed by|translated by", re.I)
HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "bye", ".", "...", "okay.", "so", "uh", "um",
    "electronically",  # a cough, heard this way several times
}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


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

    @staticmethod
    def _run(fn) -> None:
        import threading
        threading.Thread(target=fn, daemon=True).start()

    def down(self) -> None:
        self.restore_at = 0.0
        if DUCK_MUSIC and not music_app.SAVED.exists():
            self._run(lambda: music_app.lower(MUSIC_VOLUME))

    def turn_done(self) -> None:
        if music_app.SAVED.exists():
            self.restore_at = time.monotonic() + MUSIC_BACK_S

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


class Sender:
    def __init__(self, target: str | None, dry: bool) -> None:
        self.target, self.dry = target, dry

    def send(self, text: str) -> None:
        if self.dry or not self.target:
            log(f"(not sent) {text}")
            return
        subprocess.run(["tmux", "send-keys", "-t", self.target, "-l", text], check=False)
        time.sleep(0.05)
        subprocess.run(["tmux", "send-keys", "-t", self.target, "Enter"], check=False)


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
            # Made-up text: Whisper's own signs (looping output compresses well, low confidence)
            # and a phrase repeated over and over
            if s.get("compression_ratio", 0) > 2.4 or s.get("avg_logprob", 0) < -1.0 or repeats(text) \
                    or CREDIT_LINES.search(text):
                log(f"(dropped, made up by Whisper) {text}")
                continue
            kept.append(text)
        return " ".join(kept).strip()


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
    sender = Sender(args.target, args.dry_run)
    whisper = Transcriber(args.model, args.language, args.prompt)
    q: "queue.Queue[np.ndarray | None]" = queue.Queue()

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
    log("listening" + (f", sending to tmux pane {args.target}" if args.target else ", dry run"))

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
        rms = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
        speech = vad.is_speech(f.tobytes(), SR)
        talking_back = speaker.speaking()
        music.tick(talking_back, bool(turn))

        if not turn:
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
            continue

        turn.append(f)
        silent = 0 if speech else silent + 1
        if silent < END_FRAMES and len(turn) * FRAME < MAX_TURN_S * SR:
            continue

        audio = np.concatenate(turn).astype(np.float32) / 32768.0
        turn, run_speech = [], 0
        music.turn_done()
        was_barge, barged = barged, False
        pre.clear()
        if len(audio) / SR - END_FRAMES * FRAME_MS / 1000 < MIN_SPEECH_S:
            continue
        text = whisper.text(audio)
        if not args.file:  # drop what queued up while Whisper ran, except the newest 300 ms
            while q.qsize() > PREROLL:
                q.get_nowait()
        n = norm(text)
        if n in HALLUCINATIONS or not n:
            continue
        if args.prompt and n in norm(args.prompt):  # Whisper "hears" its own hint words in noise or music
            log(f"(dropped, Whisper's hint words) {text}")
            continue
        if during_reply and n not in SHORT_BARGE_OK and is_echo(text):
            log(f"(ignored, my own voice) {text}")
            continue
        if was_barge and len(n.split()) <= 2 and n not in SHORT_BARGE_OK:
            log(f"(dropped, short interruption, probably my own voice) {text}")
            continue
        if n in ("pause listening", "stop listening"):
            paused = True
            log("paused; say 'resume listening'")
            continue
        if n in ("resume listening", "start listening"):
            paused = False
            log("listening again")
            continue
        if paused:
            continue
        log(f"you: {text}")
        sender.send(text)

    if stream:
        stream.stop()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--target", help="tmux pane running Claude Code, e.g. %%3")
    p.add_argument("--language", default=config.get("listen", "language", "") or None, help="force a language, e.g. en or nl (default: detect)")
    p.add_argument("--model", default=MODEL)
    p.add_argument("--prompt", default=PROMPT, help="words Whisper should expect ('' for none)")
    p.add_argument("--vad", type=int, default=config.get("listen", "vad", 3), choices=[0, 1, 2, 3], help="webrtcvad aggressiveness")
    p.add_argument("--no-barge-in", dest="barge_in", action="store_false", default=config.get("listen", "barge_in", True),
                   help="do not listen while a reply is spoken (use with speakers if echo is a problem)")
    p.add_argument("--no-aec", dest="aec", action="store_false", default=config.get("listen", "echo_cancellation", True),
                   help="plain mic, without the echo-cancelling helper build/quack-audio")
    p.add_argument("--dry-run", action="store_true", help="print what would be sent")
    p.add_argument("--file", help="test with an audio file instead of the microphone")
    p.add_argument("--inject", metavar="FOLDER",
                   help="demo and test input: no microphone; .wav files moved into FOLDER are heard as speech")
    args = p.parse_args()
    try:
        run(args)
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
