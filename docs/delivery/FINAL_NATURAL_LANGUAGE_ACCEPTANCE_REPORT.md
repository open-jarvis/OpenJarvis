# OpenJarvis — Natural Language Understanding Acceptance Report

תאריך: 2026-12-18

## Acceptance status

**ACCEPTED WITH DOCUMENTED LIMITATIONS**

The exact Hebrew question `"מה דולק?"` now uses live Home Assistant state
through the existing MCP read tools and is no longer answered from model
knowledge or the generic fallback. Equivalent Hebrew/English and follow-up
queries were added to semantic tests.

Live REST exact state retrieval passed. A live exact-state answer was sent
through the authorized Telegram ChannelBridge as an outbound private-chat
message. A new live inbound exact Telegram response is not separately
accepted because no new user update was observed during the final test window.

## Root cause

The original failure had multiple contributing defects:

1. `/v1/chat/completions` bypassed the server agent for `"מה דולק?"` as a
   low-complexity/simple chat request.
2. The existing HA read bypasses only matched explicit entity patterns and
   narrow `"מה מצב"`/`"state of"` syntax. General live-state questions did not
   enter the HA search path.
3. MCP tool descriptions were oversized. The live MCP tool payload reached
   57,632 JSON characters, with 28,076 description characters.
4. ChannelBridge passed up to 20 prior messages into the prompt path, raising
   context pressure for the 4B model.
5. The fallback response existed to hide uncaught exceptions and could be
   returned without preserving the underlying HA/tool failure.

## Minimal fixes

No architecture or model changed. The fixes were limited to existing paths:

- `_should_bypass_server_agent()` now retains live HA state questions on the
  agent/tool path instead of direct-engine fallback.
- `_try_home_assistant_read()` now supports general live inventory reads:
  domain discovery, active-state filtering, empty-state handling, and
  unavailable/unknown reporting.
- Explicit entity state reads retain `ha_call_read_tool` and
  returned-entity/state verification.
- MCP HA tool descriptions were shortened to concise read/write/delete
  semantics.
- MCP descriptions and parameter descriptions are bounded in prompt
  construction.
- ChannelBridge caps prior prompt history to the latest 6 messages.
- `_build_messages()` and the structured prompt registry now include a clear
  live-Home-Assistant read instruction.
- The fallback still reports failures honestly, but live HA read failures
  are now expected to be diagnosed rather than hidden by tool-free chat.

## Live Home Assistant verification

Direct read-only MCP verification showed:

- Garage light: `off`
- Living-room climate: `heat`
- Other climate entities: `off`
- 15 live on entities across switches, cameras, detection settings,
  automations, and notification switches
- Unknown/unavailable states are reported rather than assumed

Live REST acceptance:

- `"מה דולק?"`: HTTP 200; live state answer; no fallback text
- `"What devices are currently on?"`: HTTP 200; live state answer
- `"המזגן עדיין עובד?"`: HTTP 200; accurate no-active result for current
  climate state
- Living-room follow-up: HTTP 200; context retained

Live Telegram:

- One authorized private-chat outbound answer was sent through
  `/v1/channels/send`.
- Exact REST answer was live and fallback-free before Telegram send.
- Telegram send status: HTTP 200 / `sent`.
- A live inbound exact response was not independently re-confirmed in the
  session window after the fix; the prior Telegram fallback session history
  is not treated as successful evidence.

## Semantic regression tests

Added semantic intent coverage for:

- `"מה דולק?"`
- `"מה דואלק?"` minor typo
- `"איזה מכשירים פועלים עכשיו?"`
- `"תבדוק אם נשאר משהו פועל."`
- `"מה מצב התאורה?"`
- `"המזגן עדיין עובד?"`
- `"ומה בסלון?"`
- `"What devices are currently on?"`
- `"Is the air conditioner still running?"`
- General chat that must not trigger HA read

Tests verify that intent equivalence works without exact-string tables.

## Test evidence

| Area | Result |
|---|---|
| Natural-language and HA orchestrator suite | passed |
| Final relevant backend/HA/Telegram suite | 372 passed |
| Telegram retry/authorization/restart selection | passed |
| Context cap test | passed |
| MCP loader tests | passed |
| Frontend Vitest suite | 166 passed |
| Frontend production build | passed |
| Changed-Python Ruff | All checks passed |

The broad historical suite was not rerun.

## Remaining limitations

- New live Telegram inbound exact verification requires a real user update
  after the fix and was not independently confirmed in the final session
  window.
- Live platform duplicate/retry injection remains unit-controlled.
- Live Group/Supergroup testing was not performed.
- Live Home Assistant writes, WhatsApp, iMessage, Calendar, Slack, and
  external writes remain outside scope.
- The engine health timeout thread caveat remains documented.

## Git and freeze confirmation

- Branch: `fix/telegram-response-reliability`
- HEAD: `632e57c66bba`
- No commit, push, merge, rebase, reset, clean, or stash was performed.
- The selected model remained `qwen3.5:4b`.
- Credentials and authorization boundaries were not changed.
