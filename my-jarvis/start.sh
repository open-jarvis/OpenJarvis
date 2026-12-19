#!/usr/bin/env bash
# Talk to Jarvis: press Enter, speak in English, pause - he answers out loud.
cd "$(dirname "$0")/.."
(ollama list >/dev/null 2>&1) || (ollama serve >/dev/null 2>&1 &)
export JARVIS_SKIP_MODEL_PICK=1
exec uv run jarvis chat --voice --persona butler "$@"
