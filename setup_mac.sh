#!/usr/bin/env bash
# One-command macOS setup for OpenJarvis + Personal Assistant Tools + J.A.R.V.I.S. HUD
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

echo "Installing OpenJarvis with memory, voice, speech, server, and cloud extras..."
uv sync --inexact \
    --extra dev \
    --extra server \
    --extra inference-google \
    --extra inference-cloud \
    --extra memory-faiss \
    --extra voice \
    --extra speech

echo "Installing APScheduler, pypdf, python-dotenv, and pywebview..."
uv pip install --python .venv/bin/python \
    "apscheduler>=3.10,<4" \
    "pypdf>=5.0" \
    "python-dotenv>=1.0" \
    "pywebview>=5.0"

mkdir -p "$HOME/.openjarvis"
if [[ ! -f "$HOME/.openjarvis/config.toml" ]]; then
    cp "$REPO_DIR/configs/jarvis-hud.toml" "$HOME/.openjarvis/config.toml"
    echo "Installed ~/.openjarvis/config.toml"
else
    echo "Existing ~/.openjarvis/config.toml kept (template available at configs/jarvis-hud.toml)"
fi

if [[ ! -f "$HOME/.openjarvis/.env" ]]; then
    cp "$REPO_DIR/.env.example" "$HOME/.openjarvis/.env"
    chmod 600 "$HOME/.openjarvis/.env"
    echo "Created ~/.openjarvis/.env — add your ELEVENLABS_API_KEY (sk_...) and GEMINI_API_KEY there."
fi

echo ""
echo "Setup complete! Launch the J.A.R.V.I.S. HUD with:"
echo "  uv run python launch_hud.py"
echo "  uv run python launch_hud.py --frameless"
echo "  uv run python launch_hud.py --browser"
