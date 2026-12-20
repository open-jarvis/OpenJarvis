#!/usr/bin/env bash
# Loads the Nexus chat model into GPU memory and pins it (keep_alive -1).
# Installed to /usr/local/bin/ollama-warm.sh and run by ollama-warm.service after ollama.service starts.
#
# The request deliberately sets no options: the Nexus app sends none either, so Ollama loads the model
# with the server default context (OLLAMA_CONTEXT_LENGTH). A different num_ctx here would make the
# app's first real request reload the model and defeat the warm-up.
set -euo pipefail

BASE="${OLLAMA_URL:-http://127.0.0.1:11434}"
MODEL="${NEXUS_WARM_MODEL:-qwen3.5:9b}"
WAIT_SECONDS="${NEXUS_WARM_WAIT:-90}"

for _ in $(seq 1 "$WAIT_SECONDS"); do
  curl -fsS -m 2 "$BASE/api/version" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS -m 2 "$BASE/api/version" >/dev/null || { echo "ollama-warm: API not ready after ${WAIT_SECONDS}s" >&2; exit 1; }

echo "ollama-warm: loading $MODEL"
start=$(date +%s.%N)
# An empty prompt loads the model without generating anything.
curl -fsS -m 300 "$BASE/api/generate" \
  -d "{\"model\":\"$MODEL\",\"prompt\":\"\",\"stream\":false,\"keep_alive\":-1}" >/dev/null
end=$(date +%s.%N)
awk -v s="$start" -v e="$end" -v m="$MODEL" 'BEGIN { printf "ollama-warm: %s resident after %.1fs\n", m, e - s }'
curl -fsS -m 5 "$BASE/api/ps"; echo
