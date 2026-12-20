#!/usr/bin/env bash
# Copies the Ollama keep-alive + warm-up files to ai-nuc and installs them. Run from this folder:
#   ./deploy.sh              install only (takes effect at the next Ollama restart)
#   ./deploy.sh --restart    install and restart Ollama now (unloads the model, then re-warms it)
# sudo on ai-nuc asks for a password, so run this from a terminal (in Claude Code: `! ./deploy.sh`).
set -euo pipefail
HOST="${NUC_HOST:-ai-nuc}"
ssh "$HOST" 'rm -rf ~/ollama-keepalive && mkdir -p ~/ollama-keepalive'
scp zz-keepalive.conf ollama-warm.service ollama-warm.sh install.sh "$HOST":~/ollama-keepalive/
ssh -t "$HOST" "sudo bash ~/ollama-keepalive/install.sh ${1:-}"
echo "Check: ssh $HOST 'ollama ps'   (UNTIL should read Forever, PROCESSOR 100% GPU)"
