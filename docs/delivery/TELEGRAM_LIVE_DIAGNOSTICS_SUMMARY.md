# Telegram Live Diagnostics Summary

תאריך: 2026-12-18

## Status

**ACCEPTED WITH DOCUMENTED LIMITATIONS**

Real inbound Telegram updates were observed after Sniffer activation.
`"מה דולק"` reached the live Home Assistant read path and Telegram acknowledged
the response. A numeric/general live probe exposed a 60-second Ollama timeout
and returned the existing fallback, so that edge is documented rather than
treated as fully accepted.

## Baseline

- Branch: `fix/telegram-response-reliability`
- HEAD: `632e57c66bba`
- Service: active on `127.0.0.1:8000`
- Health: HTTP 200
- Readiness: HTTP 200
- Bot identity: `DoronHA_bot`
- Existing Telegram allowed chat: configured
- Existing Telegram allowed user: configured
- Polling process: one clean Jarvis service process after Sniffer removal

## Diagnostics executed

- Telegram bot identity verified with `getMe`
- Existing poller/listener count verified
- Telegram outbound send verified through `ChannelBridge`
- Telegram API response verified with HTTP 200
- Telegram `ok=true` and redacted message-ID hashes were observed
- Session store was checked for an inbound update
- Telegram duplicate, authorization, queue, and retry tests were inspected
- Temporary application Sniffer instrumentation was activated, captured, and
  removed
- No second polling process or competing Telegram listener was created

## Live inbound result

Observed:

- A real private-chat update reached `inbound_received`
- It was claimed and passed authorization exactly once
- It reached `ChannelBridge`, session handling, and agent routing
- `"מה דולק"` completed the live HA read path in about `139 ms`
- Telegram API accepted the response with HTTP 200 and `ok=true`
- The authorized session activity recorded the user and assistant turns
- A live `"123"` update completed authorization and dispatch, but Ollama timed
  out after 60 seconds and returned the generic fallback

## Live outbound result

One harmless outbound Telegram send was performed through the existing
`ChannelBridge` path.

Observed:

- Bridge send attempt stage
- Telegram API HTTP 200
- Telegram `ok=true`
- Telegram API `ok=true` with a redacted returned message-ID hash
- Bridge delivery status `delivered=True`

This is verified outbound transport evidence, not proof of an inbound
round trip.

## Natural-language and HA fixes

The exact Hebrew question `"מה דולק?"` was corrected through the existing
server agent and Home Assistant read path.

Implemented:

- Live HA state intent retained on the agent path
- General HA inventory read uses domain discovery
- Explicit entity reads use `ha_call_read_tool`
- MCP HA descriptions were shortened
- ChannelBridge prior context capped to six messages
- Semantic variant tests added for Hebrew, English, and follow-ups

Verified locally:

- `"מה דולק?"`: live HA state response, no generic fallback
- `"What devices are currently on?"`: live HA state response
- `"המזגן עדיין עובד?"`: accurate no-active result
- `"ומה בסלון?"`: contextual follow-up path

## Remaining limitations

- Exact `"מה דולק"` live inbound round trip: verified
- Direct browser/chat-screen visual observation: not independently verified
- Numeric/general live `"123"` probe: Ollama timeout and generic fallback
- Live platform duplicate/replay: not triggered
- Live Telegram 429/5xx retry: unit-tested, not live-triggered
- Live Group/Supergroup: not tested
- Temporary Sniffer logs: removed

## Git and freeze state

- No commit, push, merge, rebase, reset, clean, or stash
- Working-tree changes preserved
- Model remained `qwen3.5:4b`
- Credentials and authorization policy unchanged
