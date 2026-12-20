# Ollama on ai-nuc: stay loaded, warm at startup

Problem: with `OLLAMA_KEEP_ALIVE=30m` the chat model unloads after 30 idle minutes, and the next voice
request pays a cold load (about 9 s for `qwen3.5:9b` on the RTX 3090 Ti) before the first token. A loaded
model answers in roughly 0.1 s, so the cold load is the whole "slow" experience.

Fix:

- `zz-keepalive.conf`: drop-in that sets `OLLAMA_KEEP_ALIVE=-1` (sorts after `override.conf`, so it wins) and
  makes Ollama want `ollama-warm.service`.
- `ollama-warm.service` + `ollama-warm.sh`: after every Ollama start, wait for the API, then load
  `qwen3.5:9b` and pin it. Change the model with `NEXUS_WARM_MODEL` in the unit. The warm-up request sets no
  options, matching the app, so it loads with the same context the app uses.
- `install.sh` / `deploy.sh`: install on ai-nuc. Needs sudo (password), so run `./deploy.sh` from a terminal.

Things to know:

- `OLLAMA_MAX_LOADED_MODELS=1` is unchanged. Selecting another model (for example a 27B) in the app or Open
  WebUI unloads the 9B, and with keep-alive -1 that other model then stays resident instead. Change the
  warm model if the 9B is no longer the daily driver.
- Revert: delete `zz-keepalive.conf` and `ollama-warm.service`, `systemctl daemon-reload`, restart Ollama.
- Live pin without sudo or a restart (lasts until Ollama restarts):
  `curl -s http://100.73.71.29:11434/api/generate -d '{"model":"qwen3.5:9b","prompt":"","keep_alive":-1}'`
