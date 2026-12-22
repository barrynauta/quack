#!/bin/bash
# Quack installer: everything needed to talk to Claude Code, in one go. Safe to run again.
#
#   ./install.sh               install (asks before the optional Kokoro voice, about 1 GB)
#   ./install.sh --yes         install without questions, Kokoro included
#   ./install.sh --no-kokoro   install without Kokoro: the Mac's own voice speaks
#   ./install.sh --uninstall   remove the commands (keeps your config and the downloaded models)
#
# Claude Code's hooks for quack (spoken replies, busy/idle) are in hooks/settings.json and come only with
# the sessions quack starts (claude --settings). Nothing is added to ~/.claude/settings.json; an old quack
# hook there from an earlier install is removed.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
BIN="$HOME/.local/bin"
SETTINGS="$HOME/.claude/settings.json"
CONFIG="$HOME/.config/quack/config.toml"
KOKORO_VENV="$HOME/.venvs/kokoro"

KOKORO=ask
UNINSTALL=0
for a in "$@"; do
  case "$a" in
    --yes|-y) KOKORO=yes ;;
    --no-kokoro) KOKORO=no ;;
    --uninstall) UNINSTALL=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $a (see --help)" >&2; exit 2 ;;
  esac
done

say_step() { printf '\n\033[1m%s\033[0m\n' "$1"; }
ok() { printf '  \033[32m✓\033[0m %s\n' "$1"; }
fail() { printf '  \033[31m✗\033[0m %s\n' "$1" >&2; exit 1; }

# Remove the Stop hook that earlier installs put in Claude Code's settings.json (it made every Claude Code
# session on the Mac speak). Everything else in the file stays as it is; a backup is made first.
remove_global_hook() {
  /usr/bin/python3 - "$SETTINGS" <<'EOF'
import json, shutil, sys, time
from pathlib import Path
path = Path(sys.argv[1])
data = json.loads(path.read_text()) if path.exists() else {}
stop = data.get("hooks", {}).get("Stop", [])
ours = lambda h: "quack/hooks/speak.py" in h.get("command", "")
if not any(ours(h) for group in stop for h in group.get("hooks", [])):
    print("none"); sys.exit(0)
shutil.copy(path, f"{path}.bak-quack-{time.strftime('%Y%m%d-%H%M%S')}")
for group in stop:
    group["hooks"] = [h for h in group.get("hooks", []) if not ours(h)]
data["hooks"]["Stop"] = [g for g in stop if g.get("hooks")]
if not data["hooks"]["Stop"]:
    del data["hooks"]["Stop"]
path.write_text(json.dumps(data, indent=2) + "\n")
print(f"removed (backup next to {path})")
EOF
}

if [ "$UNINSTALL" = 1 ]; then
  say_step "Removing Quack"
  "$BIN/quack-voice" off >/dev/null 2>&1 || true
  ok "old global hook in $SETTINGS: $(remove_global_hook)"
  for c in quack quack-voice; do
    if [ -L "$BIN/$c" ] && [[ "$(readlink "$BIN/$c")" == "$DIR/"* ]]; then rm "$BIN/$c"; ok "removed $BIN/$c"; fi
  done
  echo "  Kept: $CONFIG, $KOKORO_VENV and the Whisper model in ~/.cache/huggingface. Delete them by hand if you like."
  exit 0
fi

say_step "1. Checking this Mac"
[ "$(uname -m)" = arm64 ] || fail "Quack needs a Mac with Apple silicon (M1 or later)."
major="$(sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge 14 ] || fail "Quack needs macOS 14 or later (this is $(sw_vers -productVersion))."
ok "Apple silicon, macOS $(sw_vers -productVersion)"
xcode-select -p >/dev/null 2>&1 || fail "Xcode command line tools are missing. Run: xcode-select --install   then run this again."
ok "Xcode command line tools"
command -v claude >/dev/null 2>&1 && ok "Claude Code" || echo "  ! Claude Code not found: install it first (https://code.claude.com/docs/en/overview)"

say_step "2. Tools (uv, tmux, ffmpeg)"
missing=()
for t in uv tmux ffmpeg; do command -v "$t" >/dev/null 2>&1 || missing+=("$t"); done
if [ ${#missing[@]} -gt 0 ]; then
  command -v brew >/dev/null 2>&1 || fail "Missing: ${missing[*]}. Install Homebrew (https://brew.sh) or these tools, then run this again."
  echo "  installing with Homebrew: ${missing[*]}"
  brew install "${missing[@]}"
fi
ok "uv, tmux, ffmpeg"

say_step "3. Quack"
(cd "$DIR" && uv sync --quiet)
ok "Python packages (Whisper, voice detector)"
mkdir -p "$DIR/build"
if [ "$DIR/audio/main.swift" -nt "$DIR/build/quack-audio" ]; then
  swiftc -O -o "$DIR/build/quack-audio" "$DIR/audio/main.swift" 2>/dev/null || fail "could not build the echo cancellation helper (swiftc)"
fi
ok "echo cancellation helper"
if [ "$DIR/strip/main.swift" -nt "$DIR/build/quack-strip" ] &&
   ! swiftc -O -o "$DIR/build/quack-strip" "$DIR/strip/main.swift" 2>/dev/null; then
  echo "  ! could not build the on-screen strip; quack works without it"
else
  ok "on-screen strip"
fi
mkdir -p "$BIN"
ln -sf "$DIR/bin/quack" "$BIN/quack"
ln -sf "$DIR/bin/quack-voice" "$BIN/quack-voice"
ok "commands quack and quack-voice in $BIN"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "  ! $BIN is not on your PATH: add  export PATH=\"\$HOME/.local/bin:\$PATH\"  to ~/.zshrc" ;; esac
if [ ! -f "$CONFIG" ]; then
  mkdir -p "$(dirname "$CONFIG")"
  cp "$DIR/config.example.toml" "$CONFIG"
  ok "settings: $CONFIG (all optional)"
else
  ok "settings: $CONFIG (kept yours)"
fi
ok "old global hook in $SETTINGS: $(remove_global_hook) (quack passes its hooks to its own sessions only)"
"$DIR/bin/quack-voice" on >/dev/null
ok "spoken replies on (quack-voice off to stop)"

say_step "4. Voice: Kokoro (optional, about 1 GB)"
if [ -x "$KOKORO_VENV/bin/python" ] && "$KOKORO_VENV/bin/python" -c "import kokoro" 2>/dev/null; then
  ok "Kokoro already installed"
else
  if [ "$KOKORO" = ask ]; then
    read -r -p "  Install the Kokoro voice? Without it the Mac's own voice speaks. [Y/n] " answer
    case "$answer" in [nN]*) KOKORO=no ;; *) KOKORO=yes ;; esac
  fi
  if [ "$KOKORO" = yes ]; then
    uv venv --quiet --python 3.12 "$KOKORO_VENV"
    VIRTUAL_ENV="$KOKORO_VENV" uv pip install --quiet kokoro soundfile
    ok "Kokoro installed in $KOKORO_VENV"
  else
    ok "skipped: macOS say speaks (install later: ./install.sh)"
  fi
fi

say_step "Done"
cat <<EOF
  Open a terminal in a project folder and run:   quack
  The first start downloads the Whisper model (about 1.6 GB) and asks for microphone access.
  Talk, listen, talk over a reply to stop it. Settings: $CONFIG
EOF
