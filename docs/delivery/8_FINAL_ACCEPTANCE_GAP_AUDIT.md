# OpenJarvis - Final Acceptance Gap Audit

> **Historical source snapshot — 2026-12-19**
> This report describes the historical live acceptance state. It is not
> current worktree or deployment evidence.

**Date:** 2026-12-19
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Branch:** `fix/telegram-response-reliability`
**Service:** `openjarvis-local.service`
**Active PID:** `751475`
**Overall verdict:** **READY WITH DOCUMENTED LIMITATIONS**

## Executive Summary

The live service is active and healthy. Core API authentication, Telegram
update/ledger delivery, notification persistence, session isolation and
restart/failure implementation have been verified by live or isolated evidence.

The remaining independently unverified items are:

- Client-visible Telegram receipt (API and ledger evidence exist, visual receipt
  was not independently confirmed).
- Live Telegram 409/flood/5xx injection.
- Live HA read-only discovery because no authenticated HA credential/endpoint
  was available.
- Immediate API-key revocation without restart: an active process retains its
  startup-loaded key until reload/restart.

No live HA write or live Telegram message was sent outside the authorized
private-chat diagnostic flow.

## 1. Deployment Identity

| Check | Status | Evidence |
|---|---|---|
| Repository/HEAD | VERIFIED | `fix/telegram-response-reliability`, `b2fc53cd62426b518ea62bd5efb9c43fe1718602` |
| Worktree | VERIFIED | No tracked modifications; only a report file is untracked |
| Service health | VERIFIED | PID `751475`, active/running, `/health` HTTP `200` |
| API auth | VERIFIED | no key `401`, wrong key `401`, valid key `200` |
| Start time | VERIFIED | `2026-12-19 15:23:56 IST` |

## 2. Telegram Live Delivery

**Status: PARTIALLY VERIFIED**

Live update:

| Field | Evidence |
|---|---|
| Update ID | `503836322` |
| Correlation ID | `tg-503836322` |
| Ledger state | `delivered` |
| Attempts | `1` |
| Accepted/total chunks | `1/1` |
| Telegram message ID | `261` |
| Chat reference | `*7676` (redacted) |
| Delivery error/status | empty |

Live outgoing diagnostic:

- `/v1/channels/send` returned HTTP `200`
- Channel response: `status=sent`
- Telegram API/message ID was not retained in that REST response

Independent client-visible receipt:

- **NOT VERIFIED** - the API acknowledgement and ledger do not prove a recipient
  visually saw the message.

## 3. Notification Audit

**Status: VERIFIED**

Existing persisted notification records:

| Metric | Result |
|---|---|
| Sent records | `3` |
| Failed records | `0` |
| Unknown records | `0` |
| Distinct dedupe keys | `3` |
| Attempts per record | `1` |
| Pending records | `0` |

Recipient IDs and dedupe keys are private; only redacted/count evidence is
reported here. No notification was deleted or modified.

## 4. Session Continuity

**Status: VERIFIED**

Persisted evidence:

- `channel_sessions`: `2` Telegram sessions
- Distinct requester count: `1`
- Distinct owner count: `1`
- One chat history: `40` items
- Role split: `20` user, `20` assistant
- `channel_update_receipts`: `62` receipts
- Latest receipt: update `503836322`

No cross-requester or cross-chat record was found in the inspected session set.
Private message content is not reproduced.

## 5. Telegram Failure Handling

**Status: PARTIALLY VERIFIED**

Targeted tests verify:

- 409 conflict handling
- 429 and Retry-After behavior
- 5xx and network ambiguity
- `delivery_unknown`
- Duplicate update suppression
- Crash/restart recovery
- Notification queue dedupe and bounded retry

Exact test evidence:

- Telegram delivery/recovery suites: `428 passed`
- Server/channel/ledger suites: `2909 passed, 2 skipped`

Live 409, live flood/5xx injection and live network failure were not performed.
Live behavior therefore remains documented rather than directly injected.

## 6. Home Assistant

**Status: NOT VERIFIED**

Read-only HA discovery was not possible with discoverable local credentials:

- HA HTTP endpoint returned `401` unauthenticated
- HA/MCP environment metadata did not expose a usable URL/token pair
- No HA state or entity list was claimed
- No live HA write or service call was performed

Automated HA policy tests passed: `552 passed` for the HA/policy/routing suites
used in the final gap audit.

## 7. API-Key Revocation

**Status: PARTIALLY VERIFIED**

Live:

- No key: `401`
- Wrong key: `401`
- Valid key: `200`
- Config key present
- Environment key not set

Limitation:

- `revoke-key` rewrites configuration
- The running `AuthMiddleware` retains the startup-loaded key
- Immediate active-process invalidation requires reload/restart or an in-process
  key revocation mechanism

No live credential change or restart was performed during this audit.

## 8. Independent Security Finding

| Severity | Location | Finding | Confidence |
|---|---|---|---|
| 🟡 MEDIUM | `src/openjarvis/cli/auth_cmd.py:114-129` | Restart-dependent API-key revoke | `10/10` |

The finding is operational and not a Critical/High bypass.

## 9. Final Acceptance Status

**READY WITH DOCUMENTED LIMITATIONS**

## 10. Independent Review and Live Evidence

| Evidence | Verified result |
|---|---|
| Live update | `503836322` / correlation `tg-503836322` |
| Telegram ledger | `delivered`, 1 attempt, 1/1 chunks, message ID `261` |
| Live session | 2 Telegram sessions, 1 requester, 1 owner |
| Live role continuity | 40 history items, 20 user / 20 assistant |
| Live notifications | 3 sent, 0 failed, 0 pending, 0 unknown |
| Live API auth | no/wrong/valid key: `401/401/200` |
| Ollama/model | HTTP 200; live response; `qwen3.5:4b` echoed |
| Live HA | NOT VERIFIED: no usable authenticated HA URL/token pair |
| Live 409/429/5xx injection | NOT VERIFIED: intentionally not performed |
| Live client-visible receipt | NOT VERIFIED: API/ledger evidence does not prove visual receipt |

Independent review found no Critical or High code finding. One Medium
operational finding remains:

| Severity | Location | Finding | Confidence |
|---|---|---|---|
| MEDIUM | `src/openjarvis/cli/auth_cmd.py:114-129`, `src/openjarvis/server/auth_middleware.py:39-43` | API-key revoke updates configuration but not the active middleware key snapshot; reload/restart is required | `10/10` |

No live HA write, live Telegram duplicate/poller test, live 429/flood/5xx
injection, or client-visible Telegram confirmation was performed.

## 10. Independent Review and Runtime State

Independent review of the live state found no Critical or High vulnerability.
One Medium operational limitation remains:

- API-key revocation is not immediate in an already-running process; controlled
  reload/restart is required.

Runtime verification at the end of the audit:

- HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- PID: `751475`
- ActiveState/SubState: `active/running`
- `/health`: HTTP `200`
- API auth: no key `401`, wrong key `401`, valid key `200`
- Telegram status: `connected`
- Poll errors/conflicts: `0/0`
- Ledger rows: `1 delivered`
- Live update: `503836322`
- Telegram message ID: `261`
- Client-visible receipt: not independently confirmed

The live Telegram 409, flood, 5xx injection and HA read-only credential paths
remain explicitly out of scope or unavailable.

Verified:

- Live update and delivered ledger state
- Telegram API acknowledgement and private chat
- Live model response
- API-key enforcement
- No unresolved ledger rows
- Notification dedupe and sent-only queue state
- Session role pairing and requester isolation
- 409/429/5xx/unknown/crash implementation tests

Unverified:

- Client-visible Telegram receipt
- Live 409/flood/5xx injections
- Live HA read-only discovery/state
- Immediate key revocation without reload/restart

No live HA write or live Telegram duplicate message was sent. No code/config/data
changes or Git operations were performed during this audit.
