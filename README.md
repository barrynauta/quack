# Quack

Rubber-duck debugging, except the duck talks back. Talk to the Claude Code CLI instead of typing, and hear
its replies. Hands-free: no key to hold. Everything runs on your Mac: nothing you say leaves it for speech.

```
quack                  # in any project folder; arguments go to claude, e.g. quack --continue
```

This opens tmux with Claude Code on top and a small voice pane below it:

- **You talk.** The mic stays open. A voice detector (webrtcvad) hears when you start and stop, Whisper
  (`mlx-whisper`, `whisper-large-v3-turbo`, local on Apple silicon) turns it into text, and the text is typed
  into Claude Code with Enter. Talking and typing mix freely.
- **Claude answers out loud.** The Stop hook `hooks/speak.py` speaks a short version of each reply (no code,
  tables or links; long replies stop after about 450 characters with "The rest is on screen.").
- **Talk over a reply to stop it.** The reply stops and your words go through.
- **"Pause listening"** stops sending; **"resume listening"** starts again.

## Echo cancellation

With speakers, the mic hears Claude's own voice almost as loud as yours. No loudness rule tells the two apart
reliably: the duck kept interrupting itself and typing its own misheard words in as yours.
`audio/main.swift` (built to `build/quack-audio`) fixes that with macOS voice processing, the echo canceller
FaceTime uses: what the Mac plays is removed from what the mic hears. It streams the cleaned mic to the listener
and plays Kokoro's sentences (`~/.cache/quack/audio.sock`). `quack` builds it with `swiftc` the first time and
after a change; without it (or with `--no-aec`) the listener uses the plain mic and loudness rules alone.

## Voice: Kokoro

Replies are spoken by Kokoro (Kokoro-82M, local, voice `af_heart`). `quack/kokoro_speaker.py` keeps the model
loaded and speaks sentence by sentence, so a reply starts about one second after Claude finishes. It runs in its
own venv (`~/.venvs/kokoro`), listens on `~/.cache/quack/kokoro.sock` and quits after 30 minutes without work.
Without Kokoro, macOS `say` speaks instead. Other voice or speed: `QUACK_VOICE=bf_emma`, `QUACK_SPEED=1.1`.

While a reply is spoken, Apple Music is turned down.

## Install

Needs Apple silicon, [uv](https://docs.astral.sh/uv/), tmux, ffmpeg and the Xcode command line tools (`swiftc`).

```
cd mac-apps/quack && uv sync
ln -s "$PWD/bin/quack" ~/.local/bin/quack
ln -s "$PWD/bin/quack-voice" ~/.local/bin/quack-voice

# Kokoro voice (optional; without it macOS say speaks)
uv venv ~/.venvs/kokoro --python 3.12 && VIRTUAL_ENV=~/.venvs/kokoro uv pip install kokoro soundfile
```

Add the Stop hook to `~/.claude/settings.json` (use your own path to the repo):

```json
"hooks": {
  "Stop": [
    { "hooks": [ { "type": "command", "command": "/usr/bin/python3 /path/to/mac-apps/quack/hooks/speak.py", "timeout": 10 } ] }
  ]
}
```

The first run downloads the Whisper model (about 1.6 GB, to `~/.cache/huggingface`). The terminal app needs
microphone access (macOS asks once). `quack-voice on|off` switches spoken replies on or off, also outside quack.

## Options

Set `QUACK_OPTS` for the voice pane, or run the listener on its own next to a Claude Code tmux pane:

```
uv run --project mac-apps/quack quack-listen --target %3      # tmux pane id of Claude Code
  --language en       force a language (default: detect; Dutch works too)
  --no-aec            plain mic, without the echo-cancelling helper
  --no-barge-in       don't listen while a reply is spoken
  --dry-run           print instead of sending
  --file test.wav     test with an audio file instead of the mic
```

## Limits

- `quack` runs its own tmux server (`tmux -L quack`). macOS gives the microphone to the app that started the
  tmux server; in an older server started elsewhere the mic records silence without an error.
- Permission prompts in Claude Code still need the keyboard: "yes" by voice is typed as text, not chosen.
- Replies are spoken after Claude finishes, not sentence by sentence while it writes.

Not an Anthropic product; it drives the Claude Code CLI you already have.
