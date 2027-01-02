#!/usr/bin/env bash
# Start Ollama and the Jarvis web page. Safe to run again at any time.
set -euo pipefail
cd "$(dirname "$0")/.."

wait_for() {
    local url="$1" name="$2" log="$3"
    for _ in $(seq 1 90); do
        curl -fsS -o /dev/null "$url" 2>/dev/null && return 0
        sleep 1
    done
    echo "$name did not start. Last log lines from $log:" >&2
    tail -n 30 "$log" >&2
    return 1
}

if ! curl -fsS -o /dev/null http://127.0.0.1:11434/api/version 2>/dev/null; then
    setsid nohup ollama serve >"$OPENJARVIS_HOME/ollama.log" 2>&1 </dev/null &
fi
wait_for http://127.0.0.1:11434/api/version Ollama "$OPENJARVIS_HOME/ollama.log"
[[ "${1:-}" == "--ollama-only" ]] && exit 0

if ! curl -fsS -o /dev/null http://127.0.0.1:8000/health 2>/dev/null; then
    setsid nohup .venv/bin/jarvis serve --host 127.0.0.1 --port 8000 \
        >"$OPENJARVIS_HOME/server.log" 2>&1 </dev/null &
fi
wait_for http://127.0.0.1:8000/health Jarvis "$OPENJARVIS_HOME/server.log"
echo "Jarvis is ready on port 8000 (see the Ports tab)."
