#!/usr/bin/env bash
# Run ON ai-nuc as root (deploy.sh does this over ssh):  sudo bash install.sh [--restart]
#
# Installs the keep-alive drop-in and the warm-up unit. By default it does NOT restart Ollama:
# a restart unloads the model and interrupts any request in flight, so pass --restart when that is OK.
# Without --restart the settings take effect the next time Ollama restarts (or the box reboots).
set -euo pipefail
cd "$(dirname "$0")"

install -D -m 0644 zz-keepalive.conf        /etc/systemd/system/ollama.service.d/zz-keepalive.conf
install -D -m 0644 ollama-warm.service      /etc/systemd/system/ollama-warm.service
install -D -m 0755 ollama-warm.sh           /usr/local/bin/ollama-warm.sh

systemd-analyze verify /etc/systemd/system/ollama-warm.service
systemctl daemon-reload

if [[ "${1:-}" == "--restart" ]]; then
  echo "Restarting ollama (this unloads the model; ollama-warm reloads it)..."
  systemctl restart ollama
  # `Wants=` pulls ollama-warm in; wait for the oneshot to finish.
  for _ in $(seq 1 120); do
    state=$(systemctl is-active ollama-warm || true)
    [[ "$state" == "inactive" || "$state" == "failed" ]] && break
    sleep 2
  done
  journalctl -u ollama-warm --no-pager -n 8
else
  echo "Installed. Not restarted. Apply with: sudo systemctl restart ollama"
fi
systemctl show ollama -p Environment | tr ' ' '\n' | grep OLLAMA_KEEP_ALIVE || true
