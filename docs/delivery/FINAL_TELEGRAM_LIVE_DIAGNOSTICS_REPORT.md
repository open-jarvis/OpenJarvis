# OpenJarvis — Telegram Live Diagnostics Report

תאריך: 2026-12-18

## Final status

**ACCEPTED WITH DOCUMENTED LIMITATIONS**

Real inbound Telegram updates were observed after Sniffer activation through
the existing poller and authorized private-chat path. The exact live
`"מה דולק?"` request reached the live Home Assistant read bypass and returned
a real state response; Telegram acknowledged the send. The basic `"123"` live
probe exposed a real Ollama timeout and returned an honest generic fallback,
so that general-chat edge remains documented rather than being claimed as
fully accepted.

## Baseline

- Branch: `fix/telegram-response-reliability`
- HEAD: `632e57c66bba`
- Model: `qwen3.5:4b`
- Bot: `DoronHA_bot`
- `getMe`: HTTP 200
- Telegram env mode: `0600`
- Allowed chat count: 1
- Allowed user count: 1
- Active Jarvis process: one `jarvis serve --host 127.0.0.1 --port 8000`
- `/health`: HTTP 200
- `/ready`: HTTP 200
- `/v1/ready`: HTTP 200
- Temporary Sniffer instrumentation: removed after live diagnostics
- Final clean service process: one `jarvis serve --host 127.0.0.1 --port 8000`

## Root-cause findings

### Natural-language bypass

`/v1/chat/completions` used `_should_bypass_server_agent()` for trivial
questions and could bypass the Orchestrator. `"מה דולק?"` was sent directly
to the model and returned model assumptions instead of live Home Assistant
state.

Fixed:

- HA state intent retains the server agent instead of direct-engine bypass.
- General live inventory reads use `ha_search` with domain filters.
- Explicit entity reads remain on `ha_call_read_tool` with returned
  entity/state verification.

### MCP prompt/context pressure

Live MCP discovery produced a large 57,632-character tool payload with
28,076 description characters.

Fixed:

- HA MCP descriptions are concise.
- Other MCP parameter descriptions are bounded.
- Channel history sent to the model is capped to the latest 6 turns.

### Live Telegram inbound

The bot was polled once by a single existing process. After Sniffer activation,
real authorized private-chat updates were observed in sequence:

- `inbound_received`
- `update_claimed`
- `authorization_passed`
- `bridge_dispatch`
- `bridge_authorization_passed`
- `agent_entry`
- `response_generated`
- `bridge_send_attempt`
- Telegram API acknowledgement
- `dispatch_completed`

The exact `"מה דולק"` live update completed through the live HA read path.

## Live evidence

### Live REST exact state

- `"מה דולק?"`: HTTP 200
- No generic fallback
- Live response included active switches, camera, audio, automation, and
  light entities
- Read-only HA state was verified separately through `ha_search`

### Live Telegram outbound

- Authorized private-chat send: HTTP 200
- Delivered status: `True`
- Telegram API send response: `ok=True`
- Telegram returned a redacted message-ID hash during Sniffer:
  `cba28b89eb85`
- Chat observation of the exact bot response: not re-confirmed

No live outbound content is repeated in this report.

### Live Telegram inbound

- A real inbound update was observed after Sniffer activation:
  `inbound_received → update_claimed → authorization_passed`
- The update entered `ChannelBridge` and reached the agent.
- For `"מה דולק"` the `HA live-read` stage completed successfully in about
  `139 ms`; dispatch to the Telegram send returned in about `441 ms`.
- Telegram accepted the state response with HTTP 200, `ok=true`, and returned
  a redacted Telegram message-ID hash.
- The authorized Telegram session activity recorded the live user and assistant
  turns.
- A separate live `"123"` update passed authorization and dispatch, but
  Ollama timed out at 60 seconds. The response was the generic fallback and
  Telegram acknowledged it with HTTP 200 and `ok=true`.
- Direct browser/chat visual observation was not independently captured;
  therefore chat-screen observation is documented as not independently
  verified even though Telegram API acceptance and session activity are
  verified.

## Live transport and process

- Exactly one `jarvis serve --host 127.0.0.1 --port 8000` process was active
  after the credential-preserving restart.
- Bot identity `DoronHA_bot` returned `getMe` HTTP 200.
- No duplicate poller was observed.
- Real private-chat updates were claimed and processed once.
- Telegram API sends returned HTTP 200 and `ok=true`.
- Temporary verbose Sniffer logging was removed after evidence was captured.
- One general-chat live probe timed out against Ollama after 60 seconds and
  returned the existing generic fallback; this remains a documented limitation.

## Retry, queue, and security

Existing unit/controlled verification covered:

- 429 bounded retry
- permanent failure not marked sent
- queue `pending → sent`
- duplicate queue key suppression
- update receipt duplicate suppression
- authorized sender/chat separation
- shared-key and proxy fail-close behavior

A prior live notification reached durable `sent` with one attempt and remained
terminal after a restart. It is not used as a substitute for live inbound
Telegram acceptance.

## Test evidence

| Area | Result |
|---|---|
| Natural-language/HA/ChannelBridge/Telegram suite | 327 passed |
| Earlier focused NLU/agent/ChannelBridge suite | 174 passed |
| Telegram and ChannelBridge suite | passed |
| Changed-Python Ruff | All checks passed |

## Files changed for NLU diagnosis and fix

- `src/openjarvis/server/routes.py`
- `src/openjarvis/system/orchestrator.py`
- `src/openjarvis/agents/orchestrator.py`
- `src/openjarvis/smart_home/policy.py`
- `src/openjarvis/mcp/client.py`
- `src/openjarvis/tools/_stubs.py`
- `src/openjarvis/learning/intelligence/orchestrator/prompt_registry.py`
- `src/openjarvis/server/channel_bridge.py`
- focused tests under `tests/test_query_orchestrator.py`,
  `tests/agents/test_orchestrator.py`,
  `tests/server/test_channel_bridge.py`, and
  `tests/server/test_routes.py`

## Remaining limitations

- Live inbound Telegram update: VERIFIED for the exact `"מה דולק"` flow
- Direct browser/chat-screen visual observation: NOT INDEPENDENTLY VERIFIED
- General numeric/live `"123"` probe: Ollama timeout; generic fallback returned
- Live Telegram platform duplicate replay: unit-tested, not live-triggered
- Live Telegram 429/5xx failure injection: not performed against real service
- Live Group/Supergroup: not tested
- Native Rust and RAPL: environment-dependent
- Home Assistant writes: not performed

## Git and freeze confirmation

- Branch: `fix/telegram-response-reliability`
- HEAD: `632e57c66bba`
- No commit, push, merge, rebase, reset, clean, or stash.
- Model, credentials, authorization policy, and Telegram bot ownership
  were unchanged.
- Temporary application-level Sniffer instrumentation was removed.
