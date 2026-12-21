# Telegram 120/300-Second Lifecycle Report

**Date:** 2026-12-21
**Branch:** `feature/reuse-first-capability-upgrade`
**Model:** `qwen3.5:4b`
**Status:** IMPLEMENTED AND OFFLINE-VERIFIED

## Summary

The Telegram channel now has a persistent request-job lifecycle that separates
the initial response window from the absolute request deadline:

- receipt establishes an absolute 300-second request deadline;
- the first Telegram response waits for up to 120 seconds;
- at 120 seconds, a progress notification is queued exactly once;
- completion after 120 seconds and before 300 seconds is queued exactly once;
- at 300 seconds, the job is terminalized and a timeout final is queued;
- `/cancel` cooperatively cancels the active requester/chat job;
- update and notification deduplication remain durable;
- crash recovery never replays the original inbound message;
- no live Telegram, live Home Assistant, deployment, restart, commit or push
  was performed.

## Implementation

The lifecycle is implemented through existing OpenJarvis components:

- `ChannelBridge` owns the 120-second wait, 300-second timer, cancellation
  event, final/progress notification queueing, and delivery transitions;
- `SessionStore` persists `channel_request_jobs` with bounded states,
  correlation IDs, chat/requester/owner routing, absolute deadline, process
  boot identity and terminal-row pruning;
- the existing `channel_notification_deliveries` table provides deduplicated
  progress/final delivery;
- the existing Telegram delivery ledger records processing, reply generation,
  send, delivery and terminal failure states;
- `request_context` preserves an outer cancellation event through nested
  request/tool contexts.

## State and isolation guarantees

- Telegram progress/final notifications are scoped to the original
  chat/requester/owner;
- shared and synthetic principals remain blocked from personal notifications;
- terminal notification sends are fenced from replay after send attempt;
- terminal channel-job rows are pruned after seven days;
- reusing a Telegram update/correlation ID replaces only an old terminal job;
- active jobs are preserved for duplicate suppression and crash recovery;
- close/shutdown sets an explicit closing state and waits for startup/drain
  work before closing SQLite;
- restart recovery marks active jobs interrupted and uses the existing no-replay
  recovery notice/ledger behavior.

## Verification

The final focused lifecycle and recovery suite passed:

- `279` tests passed across:
  - `tests/server/test_channel_bridge.py`
  - `tests/server/test_delivery_ledger.py`
  - `tests/server/test_telegram_crash_recovery.py`
  - `tests/server/test_telegram_restart_recovery.py`
  - `tests/server/test_telegram_long_request_lifecycle.py`
- the lifecycle-only suite passed `13` tests;
- Python compilation passed for:
  - `channel_bridge.py`
  - `session_store.py`
  - `request_context.py`
  - `test_telegram_long_request_lifecycle.py`

The complete `tests/server` run passed `1936` tests and failed only the two
existing parameterizations of:

- `test_slow_local_discovery_keeps_health_endpoint_responsive`

Those two route-timing tests also fail when isolated and do not exercise
Telegram lifecycle code. No live network or live engine was used for lifecycle
verification.

## Independent review findings

Independent security and code reviews identified and closed review findings
covering deadline races, cancellation, notification replay, close/shutdown,
stale notification ownership, reused update IDs and terminal-job pruning.
Actionable changes were covered by focused SQLite/bridge/lifecycle tests.

## Authorization state

No commit, push, merge, rebase, reset, deployment, service restart, live
Telegram send, or live Home Assistant write was performed.

## 2026-12-21 final audit addendum

The focused final reliability audit remained read-only and added/fixed
deterministic coverage for early update receipt, notification send-attempt
fencing, worker TimeoutError classification, late-result persistence,
textless updates, nested deadlines and orderly shutdown.

- Final lifecycle/recovery/channel/shutdown suite: `447` passed.
- Lifecycle-only suite: `19` passed.
- Full `tests/server` suite: `1942` passed with two unrelated
  slow-local-discovery route-timing failures.
- Executive status: **READY WITH LIMITATIONS** for separately authorized
  controlled live verification.

See [12_TELEGRAM_FINAL_RELIABILITY_AUDIT.md](./12_TELEGRAM_FINAL_RELIABILITY_AUDIT.md)
for the controlled live-verification plan and exact approval boundaries.
