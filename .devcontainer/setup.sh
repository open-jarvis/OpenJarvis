#!/usr/bin/env bash
# One-time setup: install OpenJarvis, build its web page, fetch the model.
set -euo pipefail
cd "$(dirname "$0")/.."

MODEL="qwen3.5:2b"
SUDO=""
[[ "$(id -u)" -eq 0 ]] || SUDO="sudo"

$SUDO mkdir -p "$OPENJARVIS_HOME" "$OLLAMA_MODELS"
$SUDO chown "$(id -u):$(id -g)" "$OPENJARVIS_HOME" "$OLLAMA_MODELS"

echo "==> Installing OpenJarvis"
command -v uv >/dev/null || pip install --user uv
export PATH="$HOME/.local/bin:$PATH"
uv sync --extra server
uv run --no-sync --with "maturin>=1.12.6,<2" maturin develop --release \
    -m rust/crates/openjarvis-python/Cargo.toml

echo "==> Building the web page"
(
    cd frontend
    npm_spec="$(node -p 'require("./package.json").packageManager')"
    npx --yes "$npm_spec" ci --ignore-scripts
    npx --yes "$npm_spec" run build
)

echo "==> Installing Ollama and $MODEL"
if ! command -v ollama >/dev/null; then
    $SUDO apt-get update -q
    $SUDO apt-get install -y -q zstd
    curl -fsSL https://ollama.com/install.sh | sh
fi
bash .devcontainer/start.sh --ollama-only
ollama pull "$MODEL"

if [[ ! -f "$OPENJARVIS_HOME/config.toml" ]]; then
    .venv/bin/jarvis _bootstrap --write-config --engine ollama --model "$MODEL"
    .venv/bin/jarvis config set analytics.enabled false
fi
echo "==> Setup finished"
