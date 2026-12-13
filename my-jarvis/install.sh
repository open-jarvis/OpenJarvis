#!/usr/bin/env bash
# Installs "My Jarvis" (English-speaking British butler) on macOS / Linux.
# Run from inside the OpenJarvis checkout:   bash my-jarvis/install.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
MODEL="$(sed -n 's/^default_model *= *"\([^"]*\)".*/\1/p' "$HERE/config.toml" | head -1)"
cd "$REPO"

echo "==> 1/5  uv (Python package manager)"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> 2/5  OpenJarvis + voice packages (Whisper, Kokoro)"
uv sync --extra speech --extra voice

echo "==> 3/5  espeak-ng (needed by the Kokoro voice)"
if ! command -v espeak-ng >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then brew install espeak-ng
  elif command -v apt-get >/dev/null 2>&1; then sudo apt-get install -y espeak-ng portaudio19-dev
  elif command -v dnf >/dev/null 2>&1; then sudo dnf install -y espeak-ng portaudio
  else echo "   Please install espeak-ng manually."; fi
fi

echo "==> 4/5  Ollama + language model ($MODEL)"
if ! command -v ollama >/dev/null 2>&1; then
  if [[ "$(uname)" == "Darwin" ]] && command -v brew >/dev/null 2>&1; then brew install ollama
  else curl -fsSL https://ollama.com/install.sh | sh; fi
fi
(ollama list >/dev/null 2>&1) || (ollama serve >/dev/null 2>&1 &) ; sleep 3
ollama pull "$MODEL"

echo "==> 5/5  Butler persona + config"
CONF_DIR="$(uv run python -c 'from openjarvis.core.paths import get_config_dir; print(get_config_dir())')"
mkdir -p "$CONF_DIR/personas"
if [[ -f "$CONF_DIR/config.toml" ]]; then
  cp "$CONF_DIR/config.toml" "$CONF_DIR/config.toml.bak.$(date +%s)"
  echo "   Old config backed up."
fi
cp "$HERE/config.toml" "$CONF_DIR/config.toml"
mkdir -p "$CONF_DIR/personas/butler"
for f in SOUL.md USER.md; do cp "$HERE/personas/butler/$f" "$CONF_DIR/personas/butler/$f"; done
[[ -f "$CONF_DIR/personas/butler/MEMORY.md" ]] || cp "$HERE/personas/butler/MEMORY.md" "$CONF_DIR/personas/butler/"

echo
echo "Done. Start your Jarvis with:   bash my-jarvis/start.sh"
echo "(The first start downloads the voice models once, ~1 GB.)"
