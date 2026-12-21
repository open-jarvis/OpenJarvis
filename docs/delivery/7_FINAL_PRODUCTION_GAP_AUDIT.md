# OpenJarvis - Final Production Gap Audit

> **Historical source snapshot — 2026-12-19**
> This report describes the historical live gap audit. It is not current
> worktree, service, or live-verification evidence.

**Date:** 2026-12-19
**Branch:** `fix/telegram-response-reliability`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Service:** `openjarvis-local.service`
**Active PID:** `751475`
**Start time:** `2026-12-19 15:23:56 IST`
**Model:** `qwen3.5:4b`

## Overall Verdict

**READY WITH DOCUMENTED LIMITATIONS**

The live service is healthy and protected. The live Telegram update/response
ledger is delivered, but independent client-visible receipt for the live
message is not available and live 409/flood/5xx injection was not performed.
Live HA state verification was also unavailable.

## 1. Deployment Identity

| Check | Result |
|---|---|
| Repository root | `/home/doron/OpenJarvis` |
| Branch | `fix/telegram-response-reliability` |
| HEAD | `b2fc53cd62426b518ea62bd5efb9c43fe1718602` |
| Worktree | Clean for tracked files; report-only untracked file |
| Commit integrity | Present |
| Parent commit | `f8fed2d62f9cab5b140e3cbb0d9f1e7a3fbd705d` |
| Service state | `active/running` |
| PID | `751475` |
| `/health` | `200 {"status":"ok"}` |
| Working directory | `/home/doron/OpenJarvis` |
| API listener | `127.0.0.1:8000` |

The previous service PID was `461237`. It was replaced by one controlled
restart and is not the active process.

## 2. Telegram Live Update Evidence

Latest live delivered ledger row:

| Field | Safe value |
|---|---|
| Correlation ID | `tg-503836322` |
| Update ID | `503836322` |
| State | `delivered` |
| Attempts | `1` |
| Accepted chunks | `1` |
| Total chunks | `1` |
| Telegram message ID | `261` |
| Chat reference | `*7676` |
| Requester reference | hashed |
| Delivery error | none |
| Delivery HTTP status | none |

The latest update receipt is present in `channel_update_receipts`. The ledger
contains one delivered row and no unresolved rows. API acceptance and persisted
delivery evidence are verified.

**Client-visible receipt:** NOT INDEPENDENTLY VERIFIED. The API acknowledgement
and ledger state prove Telegram accepted/delivered the logical send, not that
a human visibly read or saw it in the client.

## 3. Outgoing Live Diagnostic

One harmless live diagnostic was sent through the authenticated
`/v1/channels/send` endpoint:

- HTTP `200`
- Channel: `telegram`
- Response: `status=sent`
- No private chat ID or message content in this report
- No live HA action

No second live Telegram message was sent.

## 4. Notification Audit

The existing queue contains 3 `sent` records:

- Status: `sent=3`
- Attempt count: `1` for every record
- Failed: `0`
- Unknown: `0`
- Distinct dedupe keys: `3`
- Recipient fields: redacted
- Source event names: not exposed in the existing table

The records are deduplicated, no retry is pending, and no duplicate active
queue entry was found.

## 5. Session Continuity

SQLite read-only evidence:

- 2 Telegram channel sessions
- 1 unique requester
- 1 unique owner
- Channel history items: 40 total
- Role counts: 20 user / 20 assistant
- Latest 20-item chat history ends with alternating user/assistant roles
- No cross-requester or cross-channel contamination was found in the persisted
  session set inspected

Private message content was not printed.

## 6. Telegram Failure Handling

Existing isolated tests cover:

- 409/poller conflict handling
- 429 and `retry_after`
- 5xx ambiguity
- network timeout and reset
- `delivery_unknown`
- partial multi-chunk delivery
- duplicate update suppression
- crash/restart recovery
- notification dedupe and bounded retry

The targeted Telegram suite passes `428 passed`.

Live 409, live flood control and live 5xx injection were not performed.

## 7. API Authentication

Live API matrix:

| Request | Result |
|---|---|
| `/health` no key | `200` |
| `/v1/models` no key | `401` |
| `/v1/models` wrong key | `401` |
| `/v1/models` valid key | `200` |
| `/v1/approvals/pending` no key | `401` |
| `/v1/approvals/pending` valid key | `200` |
| `/v1/channels/status` no key | `401` |
| `/v1/channels/status` valid key | `200` |

API-key source:

- `[server.auth].api_key` is configured
- `OPENJARVIS_CONFIG` is not set
- `OPENJARVIS_API_KEY` is not set

Revocation is restart-dependent for the active middleware. The CLI warning is
explicit and no live revoke was performed.

## 8. Approval State

SQLite approval state:

- Pending: `1`
- Expired: `1`
- Pending approval missing payload digest: `1`

The missing-digest pending row is fail-closed by execution claim and cannot be
claimed until the payload/digest is recreated or the action is re-queued.

No live HA write was performed.

## 9. HA Read-Only State

HA read-only verification could not be completed:

- HA credential metadata was not available in the discoverable local environment
- No HA `/api/config` or `/api/states` authentication evidence was established
- HA entity discovery and live state retrieval remain unverified

No HA write or service call was attempted.

## 10. Ollama and AI

- Ollama HTTP: `200`
- Configured model: `qwen3.5:4b`
- Ollama model list includes `qwen3.5:4b`
- Live `/v1/chat/completions`:
  - HTTP `200`
  - choices present
  - message content present
  - model echo `qwen3.5:4b`

## 11. Test Results

| Suite | Result |
|---|---|
| Security/auth/HA/Telegram/config focused suite | `2081 passed` |
| Telegram/channel suites | `428 passed` |
| Server/channel/session final suites | `2909 passed, 2 skipped` |
| Broad non-live suite | `11856 passed, 233 skipped, 20 deselected` |
| Evals/bench non-live | `670 passed, 6 skipped, 14 deselected` |
| Connector live suite | `5 live failures, 482 passed, 5 skipped` |
| Gemma/skills live | `8 live failures, 1 passed` |
| Changed-Python Ruff | All checks passed |

The live connector/Gemma/skills failures require credentials/inference infrastructure
and reproduced on the baseline export.

## 12. Security Findings

No Critical or High code finding remains in the independent deployed-state
review.

One Medium operational limitation:

- API-key revocation is restart-dependent for an active process.

No live HA write, live Telegram duplicate poller, live 409, live 5xx injection,
live flood-control test or live secret exposure occurred.

## 13. Final Verdict

**READY WITH DOCUMENTED LIMITATIONS**

Required live evidence that is verified:

- Live service health
- Live API authentication
- Live Telegram poller and authorized private chat
- Live update receipt and persisted delivery state
- Telegram API acceptance/message ID
- Live Ollama model response
- Live outbound diagnostic acceptance
- No live HA write

Remaining unverified limitations:

- Client-visible Telegram receipt
- Live 409/flood/5xx injection
- Live HA entity discovery/state due unavailable credentials
- Immediate API-key revoke in active process
