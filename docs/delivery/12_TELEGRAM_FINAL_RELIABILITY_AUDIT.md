# Telegram Final Lifecycle Reliability Audit

**Date:** 2026-12-21
**Repository:** `/home/doron/OpenJarvis`
**Branch:** `feature/reuse-first-capability-upgrade`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Model:** `qwen3.5:4b`
**Executive status:** **READY WITH LIMITATIONS**

## 1. Actual Repository State

- HEAD is unchanged at `b2fc53cd62426b518ea62bd5efb9c43fe1718602`.
- Branch is `feature/reuse-first-capability-upgrade`.
- Merge base for the baseline is also `b2fc53cd62426b518ea62bd5efb9c43fe1718602`.
- Tracked modified files: `116`.
- Untracked files: `10`.
- Staged files: `0`.
- Existing stash: one preserved entry at `stash@{0}`.
- No commit, push, merge, rebase, reset, clean, stash edit, deployment,
  service restart, Telegram poller start, Telegram send, or live Home
  Assistant operation was performed.

## 2. Notification Delivery Reliability

The implementation reuses `SessionStore.channel_notification_deliveries`,
`ChannelBridge._send_notification()`, the Telegram delivery ledger and
`TelegramChannel.send_detailed()`.

### State guarantees

- **Queued:** persistent dedup row exists for the original recipient and
  requester/owner.
- **Definitely sent:** Telegram API acknowledgement sets the ledger
  `delivered` and notification `sent`; no blind replay should occur.
- **Definitely not sent:** Telegram `delivery_failed` or a definite API 4xx
  remains retryable inside the bounded notification retry budget.
- **Send outcome unknown:** Telegram read/write ambiguity or other typed
  unknown outcome is fenced: notification `send_attempted` is persisted before
  or at the first API request, and restart clears the row from blind replay.
- **Crash before adapter attempt:** notification `send_attempted` remains
  false, so restart can retry because no API request is known to have begun.
- **Crash after adapter attempt:** notification `send_attempted` is true,
  so restart permanently avoids blind replay rather than risk a duplicate.

The current limitation is deliberate: an ambiguous send outcome is not retried
after restart, even if it later proves that no message reached Telegram. This
is the safe at-most-one-replay choice for an external HTTP service.

Progress and final notifications use independent dedup keys:
`long-progress:<correlation_id>` and `long-result:<correlation_id>`.
Terminal send-attempt state prevents a delivered or ambiguous result from being
retried blindly.

### Authorization and reuse

Notification delivery checks exact chat/requester/owner routing against the
delivery ledger. Progress/final rows cannot be redirected to a different chat
or requester. Terminal/update-ID reuse replaces old terminal channel jobs,
and stale notification process IDs are not deleted merely because a process
changed.

## 3. 300-Second Deadline and Cancellation

The outer Telegram lifecycle establishes `time.time() + 300` at receipt and
places the same correlation through `request_context`.

- Nested request contexts preserve the earliest active wall-clock deadline.
  An inner 120-second context may shorten the remaining deadline but cannot
  extend beyond the outer 300-second deadline.
- The 120-second `Future.result()` wait is only the initial response budget.
- `_expire_channel_request()` atomically pops the active in-memory state, sets
  the cooperative cancel event, cancels the future if it is still queued,
  terminalizes the channel job, and queues the timeout result.
- Worker `TimeoutError` is not assumed to mean the 300-second deadline.
  It is classified against `deadline_at`.
- Late completion after timeout/cancellation is suppressed by
  `_channel_request_accepting_result()` before assistant history or
  `pending_response` publication.
- Queued work checks the absolute deadline and cancel event before entering
  `_handle_chat_impl()`.
- The process-wide worker pool is bounded to four workers.
- Blocking model/tool operations that ignore cancellation events cannot be
  forcibly killed by Python. Their in-flight work remains bounded by the
  shared request deadline, and their late result is discarded rather than
  published or persisted.
- Orderly app shutdown calls `ChannelBridge.close()`, cancels futures/events,
  waits briefly for workers and startup drain, and closes SQLite last.

## 4. Independent Review Findings

The independent security and code reviews found and the implementation closes:

- Worker TimeoutError vs. 300-second deadline misclassification.
- Late worker persistence after timeout/cancellation.
- Durable Telegram update-ID crash seam for text and textless updates.
- Notification send outcome crash/ambiguous-send replay.
- Stale notification process ownership.
- Reused update-ID terminal channel-job rows.
- Terminal channel-job pruning.
- Orderly app shutdown not closing the bridge.

No unresolved actionable lifecycle findings remain in the offline audit.

## 5. Verification

### Focused suites

- Lifecycle-only suite: `19` passed.
- Combined ChannelBridge, ledger, crash/recovery, restart, Telegram, delivery,
  and shutdown suite: `447` passed.
- Compilation passed for lifecycle, app, channel, session-store and test files.
- `git diff --check` passed.

### Full server suite

- `1942` passed.
- `2` failed.
- Both failures are:
  `tests/server/test_routes.py::test_slow_local_discovery_keeps_health_endpoint_responsive`
  parameterizations `[False]` and `[True]`.
- They reproduce in isolation and do not enter Telegram lifecycle code.
- They are unrelated slow local-discovery timing failures.

## 6. Controlled Live-Verification Plan

No live action is authorized until the separate approvals identified below.

| # | Test | Precondition | Action | Expected result | Evidence | Cleanup | Approval |
|---|------|--------------|--------|-----------------|----------|---------|----------|
| 1 | Before-120 completion | Authorized chat; model/tool responsive | Send one normal text request | One direct final reply within 120s | Telegram chat screenshot; correlation/update ID; latency log | None | Required |
| 2 | Still running at 120 | Slow model/tool that is known safe offline | Send a request expected to exceed 120s | No final reply; one progress notification | Timestamped logs and both message IDs | Observe timeout/cancel; no duplicate | Required |
| 3 | Exactly one progress | Same slow request | Wait past 120s and observe repeated status/polling | Progress appears exactly once | Notification queue row and Telegram message ID | Observe/cancel | Required |
| 4 | Final after 120 before 300 | Slow request completes at 150-250s | Let worker complete | Exactly one final answer, no progress duplicate | Ledger state progression; final message ID | None | Required |
| 5 | Timeout at 300 | Worker/tool remains blocked | Let 300-second deadline expire | One timeout final/status; no late answer | Job state `timed_out`; ledger `delivery_failed`; result message ID | Send a short follow-up | Required |
| 6 | `/cancel` during execution | Start a slow authorized request | Send `/cancel` | One cancellation notice; late worker output discarded | Job `cancelled`; no late assistant history; no final duplicate | Wait for worker exit | Required |
| 7 | Duplicate update | Capture one update ID | Re-deliver the same Telegram update manually or through Telegram retry | Agent runs once; duplicate is suppressed | Update receipt count; one reply | None | Required |
| 8 | Duplicate notification | Trigger an acknowledged final/progress send and simulate process redelivery window | Restart only after explicit approval and observe queue | Ambiguous send fence prevents blind replay; delivered send is not repeated | Notification status/send_attempted state; message IDs | Record no duplicate | Required restart approval |
| 9 | Requester/chat routing | Use two authorized chats/requesters; one active request each | Cancel/send from each principal | Only original chat/requester receives progress/final | Routing ledger fields; Telegram chat IDs | Cancel all active jobs | Required |
| 10 | Approved restart recovery | Start a request, then stop/start the service only if separately authorized | Re-start the service within the test window | No inbound replay; interrupted row gets approved recovery notice or stored reply resend where applicable | Ledger state; notification row; no duplicate agent run | Ask user to resend if recovery policy requires | Required service restart approval |
| 11 | Telegram temporary failure/rate limit | Script/mock only is preferred; real 429 requires Telegram authorization | Trigger 429/temporary send failure | Definite failures retry within bound; unknown outcomes never blind-resend | Adapter outcome, attempts, queue state, message IDs | Wait retry budget/clear test row | Required live Telegram approval |

## 7. Remaining Limitations

- Live Telegram and live API behavior have not been verified.
- A blocking model/tool that ignores cancellation cannot be forcibly
  terminated; its result is discarded after the 300-second state.
- An unknown send outcome is not retried after restart to avoid duplicate
  external delivery.
- The two slow local-discovery route tests remain unrelated failing tests.
- The live plan requires separate approval for Telegram traffic and service
  restart. No Home Assistant live operation is part of the plan.

## 2026-12-21 worker lifecycle addendum

The worker lifecycle audit replaced the Telegram normal executor with the
existing bounded daemon runner, bounded tool/HA queues and the bounded use of
Research search/clarify. It added active/cancelled state fences, running
cancel-event tracking, repeated-lifespan runner restart and test coverage for
saturation, queued/running cancellation, late completion and shutdown.

The combined worker/Telegram/MCP/HA suite passes `626` tests. The full server
suite passes `1945` tests with the two unrelated slow local-discovery timing
parameterizations still failing. Running blocking threads cannot be forcibly
terminated; they are bounded, discarded after terminal state and prevented
from publishing late results.

## 8. Actions Requiring Separate Approval

1. Start or restart the Telegram poller or production service.
2. Send live Telegram messages or intentionally trigger live Telegram failures.
3. Perform live Telegram duplicate/redelivery tests.
4. Restart the service during an active request.
5. Perform any live Home Assistant operation.
6. Deploy or change production configuration/model settings.
