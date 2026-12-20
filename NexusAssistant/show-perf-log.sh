#!/usr/bin/env bash
set -euo pipefail

# Find the latest nexus_perf.log
LOG=$(find "$HOME/Library/Containers" "$HOME/Library/Application Support" -name "nexus_perf.log" 2>/dev/null | head -1)

if [[ -z "$LOG" ]]; then
    echo "No nexus_perf.log found in Library/Containers or Application Support"
    exit 1
fi

echo "Found: $LOG"
echo "===================="
tail -n "${1:-20}" "$LOG"