#!/usr/bin/env bash
# Copies the compose file to ai-nuc and starts Kokoro. Run from this folder: ./deploy.sh
set -euo pipefail
HOST="${1:-bryanwills@100.73.71.29}"
ssh "$HOST" 'mkdir -p ~/kokoro'
scp docker-compose.yml "$HOST":~/kokoro/docker-compose.yml
ssh "$HOST" 'cd ~/kokoro && docker compose pull && docker compose up -d && docker compose ps'
echo "Waiting for Kokoro to load…"
for i in $(seq 1 40); do
  if curl -fsS -m 3 "http://${HOST#*@}:8880/v1/audio/voices" >/dev/null 2>&1; then
    echo "Kokoro is up at http://${HOST#*@}:8880"; exit 0
  fi
  sleep 3
done
echo "Kokoro didn't answer yet; check: ssh $HOST 'cd ~/kokoro && docker compose logs --tail 50'"
