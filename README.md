# Quack

[![License](https://img.shields.io/github/license/barrynauta/quack)](LICENSE) ![Platform](https://img.shields.io/badge/platform-macOS%20%C2%B7%20Apple%20silicon-lightgrey?logo=apple) ![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white) [![Release](https://img.shields.io/github/v/release/barrynauta/quack)](https://github.com/barrynauta/quack/releases) [![Claude Code](https://img.shields.io/badge/Claude_Code-D97757?logo=claude&logoColor=white)](https://claude.com/claude-code)

<img src="docs/logo.png" width="220" alt="Quack: a rubber duck talking">

**macOS only, on Apple silicon (M1 or later).** Quack uses Apple's own speech and audio parts (MLX Whisper,
macOS echo cancellation, `afplay` and `say`), so it does not run on Intel Macs, Linux or Windows.

**A voice interface for [Claude Code](https://code.claude.com/docs/en/overview), Anthropic's coding
agent in the terminal.** You speak your request, Quack types it into Claude Code, and Claude's answer is read
back to you out loud. You can work on your code with Claude without touching the keyboard, and stop an answer
halfway by simply talking over it.

### See it work (50 s, sound on)

https://github.com/user-attachments/assets/6d13d7c4-61fa-4263-968f-6ee4f2240345

A real session on a tiny to-do app: a question, an interruption halfway through the spoken answer, and a bug fix.
Only the user's voice is synthetic (Kokoro, fed in with `--inject`); Whisper, Claude Code and the interruption are
real. The waits while Claude works are sped up.

- **Hands-free:** the mic stays open, there is no key to hold. Typing still works alongside. Push-to-talk is a setting.
- **Local:** speech recognition (Whisper) and the voice (Kokoro) run on your Mac. Nothing you say is sent
  anywhere for speech; only the text of your request goes to Claude Code, as if you had typed it.
- **Speakers or headphones:** both work; headphones make talking over a reply more reliable.

Rubber-duck debugging, except the duck talks back.

### Under the hood

Technically, Quack is speech-to-text (STT) and text-to-speech (TTS) wrapped around Claude Code, plus the tooling
that makes that loop work in a terminal. STT is Whisper (`mlx-whisper`, local), TTS is Kokoro (or macOS `say`).
Around them: a voice activity detector (webrtcvad) that hears when you start and stop, macOS echo cancellation so
the mic does not pick up the duck's own voice, a send gate that reads Claude Code's tmux pane and types only when
the input box is idle (never into a permission prompt), Claude Code hooks for busy, idle and the spoken reply,
and music ducking. No model of its own, no cloud speech service: Claude Code does the thinking.

```
quack                  # in any project folder; arguments go to claude, e.g. quack --continue
```

This opens tmux with Claude Code on top (two thirds of the window) and a voice pane below it (one third; `pane_percent` changes
that, see [Configure](#configure)):

- **You talk.** The mic stays open. A voice detector (webrtcvad) hears when you start and stop, Whisper
  (`mlx-whisper`, `whisper-large-v3-turbo`, local on Apple silicon) turns it into text, and the text is typed
  into Claude Code with Enter. Talking and typing mix freely.
- **See it before it goes.** A strip at the top of the screen shows what Whisper heard for 1.5 seconds, then it
  is sent. Wrong? Say **"cancel"** or click the strip. See [The strip](#the-strip).
- **Only when Claude waits for you.** Text goes in only when Claude is idle and its input box is on screen.
  While Claude works, or shows a permission prompt, what you say waits (the voice pane shows
  "held: waiting for Claude"). When Claude is ready it is typed into the box **without Enter**: Claude may
  be asking something new by then, and a "yes" you said earlier must not become the answer to it. Press
  Enter or say **"send"** once you have heard the question. Quack also looks at the screen a second time
  just before every Enter, so Enter never chooses "1. Yes" in a permission prompt for you.
- **Plain prompts only.** A leading `!`, `/`, `#` or `@` is removed from what you say, so speech can never
  switch Claude Code to bash mode or run a slash command.
- **Claude answers out loud.** The Stop hook `hooks/speak.py` speaks a short version of each reply (no code,
  tables or links; long replies stop after about 450 characters with "The rest is on screen.").
- **Talk over a reply to stop it.** The reply stops and your words go through.
- **"Pause listening"** stops sending and drops anything still waiting; **"resume listening"** starts again.
- **Short answers during a reply.** "Yes", "go ahead" and the like, said while Claude is still speaking a
  reply that contains the same words, are taken for Claude's own voice. Say them after the reply.
- **Rather hold a key?** With push-to-talk the mic is only heard while you hold one. See [Push-to-talk](#push-to-talk).
- **Close the terminal to stop.** Quitting Claude, closing the terminal window or detaching ends the quack
  session, and the mic is free again.

## Push-to-talk

By default the mic stays open. In a busy room, or when you talk to others too, let Quack listen only while you hold
a key:

```toml
[listen]
mode = "push"
push_key = "control+option+space"      # the default
```

- **Hold** the key, talk, let go. What you said goes to the strip and then to Claude, as usual. Silence does not end
  your turn, so you can stop and think.
- **During a reply,** pressing the key stops the voice at once.
- What the mic hears while the key is up is thrown away: it is not transcribed, kept or sent. The mic itself stays on
  (macOS shows its orange dot), because starting it at every press would lose your first word.
- The key works in every app and takes no permission: macOS tells Quack about this one combination and nothing else
  you type. It needs control, option or command, or it is one of F1 to F20. While Quack runs, no other app gets it.
- If the key cannot be used, Quack says why and does not listen. It never falls back to an open mic.

Try it once without changing your settings: `QUACK_OPTS="--mode push" quack`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests -t tests
```

About 110 tests: the transcript filters (noise, echo, short barge-ins, pause and send words), reading
Claude Code's screen (input box, permission prompts, the busy spinner), the send gate (held text, Enter only
after a second look, no leading `!` or `/`), the strip's countdown and cancel, push-to-talk, the hooks and the config reader. They need no mic, model or
tmux and use a throwaway HOME. GitHub Actions runs them on every pull request, on
Linux; a change to a Swift helper is also checked on a Mac.

## The strip

`strip/main.swift` (built to `build/quack-strip`) is a small bar at the top of the screen with the mouse pointer.
It floats above your windows and never takes the keyboard. It shows that Quack is listening or transcribing, then
your text with a countdown (`strip_hold_s`, 1.5 seconds):

- **Do nothing:** the text is sent when the countdown ends.
- **Say "cancel"** (or "never mind", "scratch that"), or **click the strip:** the text is dropped.
- **Say "send":** it goes right away.
- **Keep talking:** the countdown waits, and your new words are added to the text.

What you say while Claude is busy skips the countdown: it is held as before, and "cancel" drops that too. Once held
text is typed into the input box, delete it there. `strip_hold_s = 0` shows the text without a delay; `strip = false` switches the
strip off. If the strip cannot start, Quack sends at once, as if it were off. The strip shows your words to anyone
who can see your screen, also when you share it.

## Echo cancellation

With speakers, the mic hears Claude's own voice almost as loud as yours. No loudness rule tells the two apart
reliably: the duck kept interrupting itself and typing its own misheard words in as yours.
`audio/main.swift` (built to `build/quack-audio`) fixes that with macOS voice processing, the echo canceller
FaceTime uses: what the Mac plays is removed from what the mic hears. It streams the cleaned mic to the listener
and plays Kokoro's sentences (`~/.cache/quack/audio.sock`). `quack` builds it with `swiftc` the first time and
after a change; without it (or with `--no-aec`) the listener uses the plain mic and loudness rules alone.

## Voice: Kokoro

Replies are spoken by Kokoro (Kokoro-82M, local, voice `af_heart`), played directly so the voice keeps its warmth;
the echo cancellation removes it from the mic all the same. `quack/kokoro_speaker.py` keeps the model
loaded and speaks sentence by sentence, so a reply starts about one second after Claude finishes. It runs in its
own venv (`~/.venvs/kokoro`), listens on `~/.cache/quack/kokoro.sock` and quits after 30 minutes without work.
Without Kokoro, macOS `say` speaks instead.

## Music

Keep your music on. Apple Music or Spotify goes down to a quarter of its volume (`music_volume`) while you talk
and while a reply is spoken:

- **You start talking:** the music goes down.
- **You stop:** it comes back after 2 seconds (`music_back_after_s`), so it does not stay low while Claude thinks.
- **The reply is spoken:** it goes down again, and comes back when the reply ends.

Music the Mac plays is removed from the mic by the echo cancellation, so lyrics are not typed in as your words.
Music from another device (a speaker in the room, your phone) is not: there, headphones help.
`duck_music = false` keeps the music as it is while you talk.

## Install

A Mac with Apple silicon, macOS 14 or later and [Claude Code](https://code.claude.com/docs/en/overview).

```
git clone https://github.com/barrynauta/quack.git
cd quack && ./install.sh
```

The installer checks your Mac, installs what is missing (uv, tmux and ffmpeg via Homebrew), builds the echo
cancellation helper, puts `quack` and `quack-voice` in `~/.local/bin` and asks before installing the Kokoro
voice (about 1 GB; without it the Mac's own voice speaks). It is safe to run again.

The installer does not touch `~/.claude/settings.json`. Quack's hooks (the spoken reply, and busy or idle for
the listener) are in `hooks/settings.json`, and `quack` gives them only to the Claude Code it starts
(`claude --settings`). Other Claude Code sessions on your Mac (the desktop app, scheduled runs) stay quiet.
An older Quack put the speak hook in `~/.claude/settings.json` for every session: run `./install.sh` again
and it is removed (backup first).

```
./install.sh --yes          # no questions, Kokoro included
./install.sh --no-kokoro    # without Kokoro
./install.sh --uninstall    # remove the commands; keeps your settings and downloaded models
```

Then run `quack` in a project folder. The first start downloads the Whisper model (about 1.6 GB, to
`~/.cache/huggingface`) and macOS asks once for microphone access for your terminal app.
`quack-voice on|off` switches spoken replies on or off (`quack` turns them on when it starts);
`quack-voice reload` restarts the Kokoro speaker after a settings change.

## Configure

Everything is optional. Copy the example and change what you like:

```
mkdir -p ~/.config/quack && cp config.example.toml ~/.config/quack/config.toml
```

| Setting | Default | What it does |
|---|---|---|
| `[voice] engine` | `"kokoro"` | `"say"`: always the macOS voice (`say_voice`), e.g. for a language Kokoro lacks |
| `[voice] kokoro_voice` | `"af_heart"` | Kokoro voice, e.g. `bf_emma`, `am_michael`; its first letter sets the pronunciation (`a` American, `b` British) |
| `[voice] speed` | `1.0` | `1.1` is a bit faster |
| `[voice] max_chars` | `450` | longer replies stop at the last full sentence before this... |
| `[voice] cut_text` | `"The rest is on screen."` | ...and end with this |
| `[voice] music_volume` | `0.25` | Apple Music or Spotify volume while a reply is spoken, as a share |
| `[voice] say_voice` | `"Ava (Premium)"` | macOS `say` voice when Kokoro is missing |
| `[voice] gain` | `2.0` | louder or softer voice; peaks are kept from distorting |
| `[voice] playback` | `"direct"` | `"aec"`: play through the echo canceller's output (quieter, thinner, like a call) |
| `[voice] kokoro_idle_min` | `30` | the Kokoro speaker quits after this many idle minutes |
| `[voice] skip` | `[]` | regular expressions, matched per line (`^` is a line start): text that matches stays on screen but is not spoken, see below |
| `[listen] mode` | `"open"` | `"push"`: the mic is only heard while you hold `push_key`, see [Push-to-talk](#push-to-talk) |
| `[listen] push_key` | `"control+option+space"` | the key for push-to-talk |
| `[listen] language` | `""` | `""` detects; `"en"` or `"nl"` forces a language |
| `[listen] prompt` | Claude Code words | words Whisper should expect: your project names, jargon, with commas between them. On noise Whisper may repeat a piece of this list; Quack drops that. With another language than English: none, see below |
| `[listen] drop_phrases` | `[]` | lines Whisper makes up from noise in your language, never sent, e.g. `["see you next time"]` |
| `[listen] model` | `whisper-large-v3-turbo` | any mlx-whisper model |
| `[listen] end_silence_s` | `0.8` | this much silence ends your turn |
| `[listen] barge_hold_s` | `0.45` | talk this long over a reply to stop it... |
| `[listen] barge_factor` | `2.5` | ...and this much louder than what is left of its echo |
| `[listen] vad` | `3` | how strict the speech detector is, 0 to 3 |
| `[listen] echo_cancellation` | `true` | `false`: plain mic |
| `[listen] barge_in` | `true` | `false`: don't listen while a reply is spoken |
| `[listen] duck_music` | `true` | turn Apple Music or Spotify down while you talk too, not only while Claude talks |
| `[listen] music_back_after_s` | `2.0` | music comes back this long after you stop talking |
| `[listen] strip` | `true` | show what Quack heard at the top of the screen; `false`: no strip, send at once |
| `[listen] strip_hold_s` | `1.5` | the strip shows your text this long before it is sent; `0`: no delay |
| `[listen] pane_percent` | `33` | height of the voice pane, as a percentage of the window (10 to 80); Claude gets the rest |

`[listen]` changes count from the next `quack` start; `[voice]` changes from the next reply, except the Kokoro
voice and speed: run `quack-voice reload`. Another file: `QUACK_CONFIG=/path/to.toml`.
`QUACK_VOICE` and `QUACK_SPEED` in the environment win over the file, and command-line options win over both.

**Shown, not spoken.** If your replies always open with a line you need on screen but not in your ear, such as a
date and time stamp, list a pattern for it under `skip`. For example, this line in your CLAUDE.md:

```markdown
Start every answer with the current date and time in bold, taken from the machine in the same turn
(`date "+%a %d %b %Y %H:%M:%S %Z"`), e.g. **Mon 21 Dec 2026, 22:46:57 CET.**
```

gives every reply a stamp that is useful on screen and noise when spoken. This pattern keeps it quiet (single
quotes keep the backslashes as they are):

```toml
[voice]
# "**Mon 21 Dec 2026, 22:46:57 CET.**" at the start of a line
skip = ['^\*\*\w{3} \d{1,2} \w{3} \d{4}, [\d:]+ \w+\.\*\*']
```

`skip` takes any number of patterns, in one list on one line. A second example: a SessionStart hook that makes Claude
open with a status line, such as `🟢 qmd healthy: 3 collections, MCP up`. This list keeps both quiet:

```toml
[voice]
# the date stamp, and the whole line when the status is healthy
skip = ['^\*\*\w{3} \d{1,2} \w{3} \d{4}, [\d:]+ \w+\.\*\*', '^\S* ?qmd healthy.*$']
```

The second pattern matches only the healthy line, so a status line that reports a problem is still spoken.

A pattern that is not a valid regular expression is reported and ignored; the rest of the reply is still spoken.

## Other languages

Quack works in any language Whisper understands (about 100). Claude Code answers in the language you speak to
it. Only the spoken answer needs a voice for your language. Three steps:

**1. Listening.** Nothing to do: Whisper detects the language. To force it, for example Romanian:

```toml
[listen]
language = "ro"                                    # ISO code: ro, nl, de, fr, es, pl, ...
prompt = "Bună, lucrăm la cod cu Claude Code."     # a short sentence in your language
```

Give the prompt as a short sentence in your language, not a list of English words. With Romanian and the
English word list, Whisper wrote "Da" in Cyrillic letters and "Opțiunea B" as "Opción AB"; a Romanian sentence
fixed both. When you force a language other than English and set no prompt, Quack uses none.

In silence or room noise Whisper sometimes "hears" a line from a video, like "thanks for watching" or
"see you at my next recipe". Quack drops these: short bits Whisper is unsure of, and common outros in several
languages. If one in your language still gets through, add it:

```toml
[listen]
drop_phrases = ["ne vedem data viitoare"]           # a line that contains one of these is not sent
```

**2. Does Kokoro have a voice for your language?** Kokoro speaks American and British English, Spanish, French,
Italian, Brazilian Portuguese, Hindi, Japanese and Mandarin. The voice list is on
[Kokoro's model page](https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md); the first letter of a voice is
its language (`e` Spanish, `f` French, `i` Italian, `p` Portuguese, `h` Hindi, `j` Japanese, `z` Mandarin).

- **Yes:** set that voice, then run `quack-voice reload`. Languages other than English also need espeak-ng
  (`brew install espeak-ng`); Japanese and Mandarin need `uv pip install "misaki[ja]"` or `"misaki[zh]"` in the
  Kokoro venv.

  ```toml
  [voice]
  kokoro_voice = "ff_siwis"               # French
  ```

- **No** (Dutch, German, Romanian, Polish, ...): use the Mac's own voice. See which ones you have with
  `say -v '?' | grep ro_RO` (use your language code); add more under System Settings > Accessibility >
  Spoken Content > System Voice > Manage Voices. Then:

  ```toml
  [voice]
  engine = "say"
  say_voice = "Ioana"                     # Romanian; e.g. "Xander" for Dutch, "Anna" for German
  ```

**3. The closing words.** Long answers end with "The rest is on screen." Say it in your language:

```toml
[voice]
cut_text = "Restul este pe ecran."
```

## Options

Set `QUACK_OPTS` for the voice pane, or run the listener on its own next to a Claude Code tmux pane.
On its own it has no busy or idle hooks, so it only checks the screen: it sends when the input box shows and
no permission prompt.

```
uv run --project quack quack-listen --target %3      # tmux pane id of Claude Code
  --language en       force a language (default: detect; Dutch works too)
  --mode push         push-to-talk (--push-key f13 for another key)
  --no-aec            plain mic, without the echo-cancelling helper
  --no-barge-in       don't listen while a reply is spoken
  --no-strip          no on-screen strip, send at once
  --dry-run           print instead of sending
  --file test.wav     test with an audio file instead of the mic
  --inject FOLDER     demos and tests: no mic; .wav files moved into FOLDER are heard as speech
```

## Limits

- `quack` runs its own tmux server (`tmux -L quack`). macOS gives the microphone to the app that started the
  tmux server; in an older server started elsewhere the mic records silence without an error.
- Permission prompts in Claude Code still need the keyboard: what you say then waits until the prompt is gone.
- One quack listens at a time. A second `quack` (in another folder) opens Claude as usual, but its voice pane
  says another quack already has the mic, and does not listen. Close the first one for voice in the second.
- Pressing Esc stops Claude without the hook that says it is idle. Quack then waits until the input box has
  been calm for 3 seconds before it sends.
- Replies are spoken after Claude finishes, not sentence by sentence while it writes.

Not an Anthropic product; it drives the Claude Code CLI you already have.

## FAQ: why not quick write or `/voice`?

Anthropic has two voice inputs of its own. Both are good, and they do a different job:

- **Quick write** (beta in the Claude desktop app, Dec 2026) is dictation for almost any app on your computer:
  hold a shortcut, talk, and the text appears where the cursor is. A second shortcut asks Claude to draft or
  edit text. It does not read anything back to you.
- **`/voice`** in Claude Code turns your speech into a prompt, by holding a key or tapping it. Claude's answer
  stays on screen.

Quack is for a spoken conversation with Claude Code:

| | Quick write | `/voice` | Quack |
|---|---|---|---|
| Where | Almost any app | Claude Code | Claude Code (in tmux) |
| Start talking | Hold a shortcut | Hold or tap a key | Just talk, the mic stays open (or hold a key, if you like) |
| Sends the prompt | You do | You do | When you stop talking |
| Reads the answer aloud | No | No | Yes |
| Talk over an answer to stop it | No | No | Yes |
| Speech recognition | Anthropic | Anthropic | Whisper, on your Mac |
| Platforms | Mac, Windows, Linux | Where Claude Code runs | Mac, Apple silicon |

They mix fine: use quick write in your mail and chat apps, and Quack when you work with Claude Code hands-free.

## Sibling: Paddle

[Paddle](https://github.com/barrynauta/paddle) is Quack's sibling. Quack gives Claude Code ears and a voice;
Paddle gives it hands on the desktop: an MCP server that reads and operates macOS apps through the
accessibility tree, not screenshots. They work nicely together: you ask out loud, and Claude can read a window,
press a button or fill in a field in another app while it answers. Each runs fine on its own.

## License

MIT, see [LICENSE](LICENSE). Quack started in [mac-apps](https://github.com/barrynauta/mac-apps) and moved here with its history on 17 Dec 2026.
