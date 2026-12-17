#!/usr/bin/env python3
"""Kokoro speaker: keeps the Kokoro text-to-speech model loaded and speaks Claude's replies.

Runs with the Kokoro venv (~/.venvs/kokoro), not the quack venv. Started on demand by the
Stop hook hooks/speak.py (or by quack at launch) and exits after IDLE_S without work.

Protocol, one JSON line per connection on the Unix socket SOCK:
  {"cmd": "say", "text": "..."}   stop what is playing, then speak this, sentence by sentence
  {"cmd": "stop"}                 stop at once
  {"cmd": "ping"}                 answer "ok"
While it speaks, the file SPEAKING exists (quack's listener watches it to allow interrupting).
Audio is made per sentence, so the first words come after about one second. It is played through
quack-audio (AUDIO_SOCK, echo cancellation) while that runs, otherwise with afplay.
Everything runs locally: nothing leaves the Mac.
"""
import json, os, queue, re, shutil, signal, socket, subprocess, sys, tempfile, threading, time, wave
from pathlib import Path

STATE = Path.home() / ".cache" / "quack"
SOCK = STATE / "kokoro.sock"
SPEAKING = STATE / "speaking"
AUDIO_SOCK = STATE / "audio.sock"  # quack-audio: plays through the echo canceller while it runs
KEEP = STATE / "keep-audio"  # demo recordings: holds a folder; each sentence played is copied there, named by its start time
PLAYING = STATE / "playing"  # exists from the moment sound starts until the reply ends; the listener learns the echo from then
sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402  quack/config.py, next to this file

VOICE = config.get("voice", "kokoro_voice", "af_heart", env="QUACK_VOICE")
SPEED = config.get("voice", "speed", 1.0, env="QUACK_SPEED")
IDLE_S = config.get("voice", "kokoro_idle_min", 30) * 60
# "direct": afplay, the plain voice; macOS voice processing still removes it from the mic. "aec": play through
# quack-audio's voice-processing output, which sounds quieter and thinner (the call sound).
PLAYBACK = config.get("voice", "playback", "direct")
# Kokoro peaks at about a third of full scale, and macOS lowers other sound a little while voice processing runs:
# make it louder. The peak is kept under full scale, so loud sentences do not distort.
GAIN = config.get("voice", "gain", 2.0)
SR = 24000


def _keep(path: "Path | None", kind: str) -> None:
    """For demo videos: copy what is played to the KEEP folder, so the sound track can be rebuilt afterwards."""
    try:
        folder = Path(KEEP.read_text().strip()).expanduser()
    except OSError:
        return
    folder.mkdir(parents=True, exist_ok=True)
    name = folder / f"{time.time():.3f}-{kind}.wav"
    if path:
        shutil.copy(path, name)
    else:
        name.touch()


def _audio(line: str, wait: float) -> str | None:
    """One command to quack-audio; its answer, or None when it is not there."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
            c.settimeout(wait)
            c.connect(str(AUDIO_SOCK))
            c.sendall(line.encode() + b"\n")
            return c.recv(256).decode()
    except OSError:
        return None


class Speaker:
    def __init__(self) -> None:
        from kokoro import KPipeline
        # The first letter of a Kokoro voice is its language: af_heart American, bf_emma British (b), ef_dora Spanish ...
        # so the words are pronounced the way the voice expects. Unknown letter: American English.
        lang = VOICE[:1] if VOICE[:1] in "abefhijpz" and VOICE[1:2] in ("f", "m") else "a"
        self.pipe = KPipeline(lang_code=lang, repo_id="hexgrad/Kokoro-82M")
        self.gen = 0  # bumped on every new say or stop; older work is dropped
        self.lock = threading.Lock()
        self.player: subprocess.Popen | None = None
        self.jobs: "queue.Queue[tuple[int, str]]" = queue.Queue()
        self.last_work = time.monotonic()
        self.tmp = Path(tempfile.mkdtemp(prefix="kokoro-speak-"))
        threading.Thread(target=self._worker, daemon=True).start()

    def say(self, text: str) -> None:
        self.stop()
        with self.lock:
            gen = self.gen
        SPEAKING.touch()
        self.jobs.put((gen, text))

    def stop(self) -> None:
        with self.lock:
            self.gen += 1
            p = self.player
        if p and p.poll() is None:
            p.terminate()
        if AUDIO_SOCK.exists():
            _audio("stop", wait=1)
        if PLAYING.exists():
            _keep(None, "stop")
        SPEAKING.unlink(missing_ok=True)
        PLAYING.unlink(missing_ok=True)

    def _worker(self) -> None:
        while True:
            gen, text = self.jobs.get()
            self.last_work = time.monotonic()
            try:
                for i, part in enumerate(self.pipe(text, voice=VOICE, speed=SPEED, split_pattern=r"(?<=[.!?])\s+|\n+")):
                    if gen != self.gen:
                        break
                    audio = part.audio
                    if audio is None:
                        continue
                    samples = audio.numpy()
                    peak = float(abs(samples).max()) or 1.0
                    samples = samples * min(GAIN, 0.95 / peak)
                    pcm = (samples.clip(-1, 1) * 32767).astype("int16").tobytes()
                    path = self.tmp / f"{gen}-{i}.wav"
                    with wave.open(str(path), "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)
                    with self.lock:
                        if gen != self.gen:
                            break
                        PLAYING.touch()
                        _keep(path, "say")
                        self.player = None
                        if PLAYBACK == "direct" or not AUDIO_SOCK.exists():
                            self.player = subprocess.Popen(["afplay", str(path)])
                    if self.player:
                        self.player.wait()
                    elif _audio(f"play {path}", wait=120) is None:  # helper gone: play it the old way
                        with self.lock:
                            if gen != self.gen:
                                break
                            self.player = subprocess.Popen(["afplay", str(path)])
                        self.player.wait()
                    path.unlink(missing_ok=True)
            except Exception as e:  # never let one bad reply kill the speaker
                print(f"error: {e}", file=sys.stderr, flush=True)
            with self.lock:
                if gen == self.gen and self.jobs.empty():
                    SPEAKING.unlink(missing_ok=True)
                    PLAYING.unlink(missing_ok=True)
            self.last_work = time.monotonic()


def main() -> None:
    if config.get("voice", "engine", "kokoro") == "say":
        print("voice engine is say (config): Kokoro speaker not started", flush=True)
        return
    STATE.mkdir(parents=True, exist_ok=True)
    SOCK.unlink(missing_ok=True)
    SPEAKING.unlink(missing_ok=True)
    PLAYING.unlink(missing_ok=True)
    sp = Speaker()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCK))
    os.chmod(SOCK, 0o600)
    srv.listen(4)
    srv.settimeout(30)

    def bye(*_):
        sp.stop()
        SOCK.unlink(missing_ok=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, bye)
    print(f"kokoro speaker ready, voice {VOICE}, language {sp.pipe.lang_code}", flush=True)
    while True:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            if not SPEAKING.exists() and time.monotonic() - sp.last_work > IDLE_S:
                bye()
            continue
        with conn:
            try:
                msg = json.loads(conn.makefile().readline() or "{}")
            except ValueError:
                continue
            cmd = msg.get("cmd")
            if cmd == "say" and msg.get("text"):
                sp.say(re.sub(r"\s+", " ", msg["text"]).strip())
            elif cmd == "stop":
                sp.stop()
            elif cmd == "quit":
                conn.sendall(b"ok\n")
                bye()
            conn.sendall(b"ok\n")


if __name__ == "__main__":
    main()
