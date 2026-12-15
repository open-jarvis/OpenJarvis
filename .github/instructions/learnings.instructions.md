---
description: Reusable repository learnings from Jarvis implementation failures and QA
applyTo: 'src/openjarvis/server/**,tests/server/**,src/openjarvis/tools/storage/**,docs/local-jarvis.md'
---

# Repository Learnings

## Memory fallback contract

- Treat the Rust memory extension as optional acceleration, not as a prerequisite
  for SQLite memory. If `openjarvis_rust` cannot be imported, `SQLiteMemory`
  must remain usable and memory routes must return a healthy fallback state.
- Do not keep tests that expect 503 solely because Rust is missing. Update them
  to verify fallback store/search/index/config behavior. Reserve 503 for a backend
  that cannot be constructed at all.

## Browser chat UI

- Never put dynamic model names, channel statuses, or API responses into
  `innerHTML`. Use `textContent` or DOM nodes.
- Chat requests must preserve prior user/assistant turns or a session ID.
  Sending only the latest prompt breaks continuity and makes the visible chat
  differ from model context.
- Treat no API key and invalid API key as separate states. The UI must show
  the missing-key prompt or an explicit 401 without showing a fake success.
- A LAN HTTP server transports a Bearer key in plaintext. Prefer loopback or
  HTTPS/Tailscale and warn users before exposing a key to a LAN origin.

## GUI QA

- Route status tests alone are insufficient. Verify missing/invalid/valid keys,
  chat submit behavior, displayed replies, localStorage origin behavior,
  dashboard 401 handling, and live HTTP headers.
- When a dashboard fetch receives 401, display an authentication status instead
  of silently leaving zero values and retrying indefinitely.
- Run the complete `tests/server` suite for server changes, and add a focused
  test for any changed route or embedded browser script.

## Ollama local-runtime optimization

- Keep the fast `qwen3.5:4b` model resident with `keep_alive=30m` after a warm
  request, use context `8192`, disable thinking for normal smart-home/chat
  tasks, and cap short replies with `num_predict=256`.
- Do not enable Vulkan iGPU as the default based only on driver availability;
  benchmark CPU and Vulkan with identical prompts and keep the faster path.
  A warm 4B CPU run on this host measured load `0.001s` and `12.52`
  average eval tokens/s in the optimization check.
- Poll the savings dashboard at 30 seconds or slower once it is auth-aware.
  Five-second polling adds API and browser work without improving the visible
  result while most usage is idle.
