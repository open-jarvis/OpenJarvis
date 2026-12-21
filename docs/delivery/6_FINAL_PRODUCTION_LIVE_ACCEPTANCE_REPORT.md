# OpenJarvis - Final Production Live Acceptance Report

> **Historical source snapshot — 2026-12-19**
> This report describes the live state recorded in the historical source
> snapshot. It is not current worktree or production-process evidence.

**Date:** 2026-12-19
**Branch:** `fix/telegram-response-reliability`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Model:** `qwen3.5:4b`
**Service:** `openjarvis-local.service` / direct `jarvis serve`
**Status:** **READY WITH DOCUMENTED LIMITATIONS**

## Executive Summary

The release is active on the live loopback server and core API, model, Telegram
polling, session, delivery-ledger and authentication paths were verified. One live
Telegram inbound update and its delivered response are persisted in the delivery
ledger. A single harmless live outbound diagnostic was accepted by the Telegram
API through the channel service.

The live client-visible receipt was not independently confirmed. Live 409,
flood-control and injected-5xx behavior, and live HA writes, remain out of scope.

## Repository and Runtime

- HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Branch: `fix/telegram-response-reliability`
- Working tree: clean for tracked files
- Untracked: only the documentation report was not part of the external commit
- No commit, push, reset, clean, stash, rebase or merge performed
- No model substitution
- Service PID: `751475`
- Start time: `2026-12-19 15:23:56 IST`
- Working directory: `/home/doron/OpenJarvis`
- Health: HTTP `200 {"status":"ok"}`

## API Authentication

Live matrix:

| Request | Result |
|---|---|
| `/health` | `200` |
| `/v1/models` no key | `401` |
| `/v1/models` wrong key | `401` |
| `/v1/models` valid key | `200` |
| `/v1/approvals/pending` no key | `401` |
| `/v1/approvals/pending` valid key | `200` |
| `/v1/channels/status` no key | `401` |
| `/v1/channels/status` valid key | `200` |

The configured key is sourced from `[server.auth].api_key`; no key value is
included in this report.

## Ollama and AI

- Ollama HTTP: `200`
- Model configured: `qwen3.5:4b`
- Ollama model list includes `qwen3.5:4b`
- Live `/v1/chat/completions` response:
  - HTTP `200`
  - choices present
  - message content present
  - model echoed `qwen3.5:4b`

## Telegram Live Evidence

### Live inbound and delivery ledger

One live update was persisted and reconciled:

- Correlation ID: `tg-503836322`
- Update ID: `503836322`
- Ledger state: `delivered`
- Attempts: `1`
- Accepted chunks: `1`
- Total chunks: `1`
- Telegram message ID: `261`
- Chat reference: `*7676` (private chat, redacted)
- Sender reference: hashed
- Delivery reason: empty; no `delivery_failed` or `delivery_unknown`

The update receipt is present in `channel_update_receipts`. The live session
history has 20 items and its latest ten roles end in a user/assistant sequence
with the latest role as `assistant`; private content is not reproduced.

### Live outgoing diagnostic

A single harmless live diagnostic was sent through the authenticated
`/v1/channels/send` endpoint to the authorized private chat:

- HTTP `200`
- Response: `{"status":"sent","channel":"telegram"}`
- No live HA action was performed
- No private chat ID or content is included in this report

The direct outgoing endpoint is API-accepted, but the live client-visible
screen/notification was not independently observed. A Telegram API/ledger
acknowledgement therefore must not be described as proof of visible receipt.

### Poller and 409 status

- Channel status: `connected`
- Poll errors: `0`
- Conflict count: `0`
- Consecutive conflicts: `0`
- Exactly one production OpenJarvis server process is visible

Live 409, flood-control and injected-5xx tests were not performed.

## Telegram Persistence

SQLite read-only evidence:

- `channel_delivery_ledger`: present
- `channel_notification_deliveries`: present
- Total ledger rows: `1`
- Delivery counts:
  - `delivered`: `1`
  - `delivery_unknown`: `0`
  - `delivery_failed`: `0`
  - `unresolved`: `0`
- Notification deliveries: `sent=3`

## HA Read-Only Verification

- HA credentials were not available in the discoverable local HA environment
  metadata used for this check.
- No live HA state, entity discovery or config result could be claimed.
- No HA write or service call was performed.

This is a documented limitation, not a security pass for live HA state.

## Security and Authorization

- Protected API routes reject missing and wrong keys.
- Valid key can list approvals and channel status.
- Approval payload and requester binding remains server-side.
- T3 cannot be bulk-approved.
- A legacy live approval is present but has no payload digest and is fail-closed.
- No model authority or HA write was exercised.
- Telegram recipient allowlist and private-chat receipt are configured.

## Test Summary

| Verification | Result |
|---|---|
| Security, HA, auth, approval and memory suites | `2081 passed` |
| Telegram delivery/recovery suites | `428 passed` |
| Server/channels/sessions final suites | `2909 passed, 2 skipped` |
| Config/tools/utility suites | `167 passed` |
| Broad non-live suite | `11856 passed, 233 skipped, 20 deselected` |
| Evals/bench non-live | `670 passed, 6 skipped, 14 deselected` |
| Changed-Python Ruff | All checks passed |

External/live suites:

- 5 connector live failures: missing credentials/live external state
- 8 Gemma/skills live failures: model/inference or skill infrastructure unavailable
- 13 of these failures reproduced on the baseline export and are not regressions

## Independent Review

The independent post-activation review found no Critical or High code
vulnerability. One Medium operational limitation remains:

- `revoke-key` does not invalidate a key already held by a running
  `AuthMiddleware`. Controlled reload/restart is required.

## Final Verdict

**READY WITH DOCUMENTED LIMITATIONS**

Verified:

- Deployed commit and service activation
- Health
- API authentication
- Ollama and `qwen3.5:4b` live chat response
- Telegram poller connected
- Live authorized private-chat update and delivered response
- Telegram API acceptance/message ID/ledger state
- Session continuity metadata
- No live HA write
- No live duplicate poller

Not independently verified:

- Client-visible receipt of the live Telegram message
- Live 409 conflict injection
- Live Telegram flood-control behavior
- Live 5xx ambiguity injection
- Live HA entity discovery/state due to unavailable credentials

The outstanding live client-visible confirmation and live 409/5xx/HA scenarios
require separate authorization or user-visible confirmation.
