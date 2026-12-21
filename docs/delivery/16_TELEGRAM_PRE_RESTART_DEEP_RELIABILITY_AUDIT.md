# Telegram Pre-Restart Deep Reliability Audit

**Audit date:** 2026-12-21  
**Repository:** `/home/doron/OpenJarvis`  
**Branch:** `feature/reuse-first-capability-upgrade`  
**Reported HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`  
**Runtime PID:** `1319592`  
**Model:** `qwen3.5:4b`

## 1. Updated readiness verdict

**NOT READY**

Controlled Telegram Live E2E remains blocked by the unresolved runtime/disk mismatch and database migration evidence.

The current disk implementation has substantial offline evidence for the 120/300 lifecycle, crash recovery, notification deduplication, authorization, and queue saturation. However, PID `1319592` was started before the relevant 2026-12-21 source/PYC updates, `/home/doron/.openjarvis/sessions.db` lacks `channel_request_jobs`, and no restart/migration has established that the current code is the code that owns the live poller.

## 2. Evidence legend

- **Live verified:** observed from PID `1319592`, `/proc`, local sockets, or an authenticated local status endpoint.
- **Read-only verified:** determined from read-only disk, SQLite, source, journal, or git inspection.
- **Offline test verified:** passed in isolated tests; no live process or production database was used.
- **Inferred:** a source-level conclusion not independently proven by live execution.
- **Unknown:** evidence could not be collected safely or without mutation.

## 3. Startup and migration reliability

### Startup order

The relevant startup path is in `src/openjarvis/cli/serve.py`:

1. Load configuration and credentials.
2. Discover and construct the inference engine.
3. Select and configure the model.
4. Initialize memory, telemetry, security, and agent components.
5. Recover interrupted approval leases.
6. Construct the raw channel backend.
7. Wire channel tools and the `JarvisSystem`.
8. Construct `ChannelBridge`.
9. Construct `SessionStore`, which runs `_create_tables()` and `_create_delivery_ledger()`.
10. Wire the channel system.
11. Start the transport poller.
12. Create the FastAPI app and then run its startup lifecycle.

The exact pre-poller block is at `src/openjarvis/cli/serve.py:950-1055`.

`SessionStore()` runs migrations before `ChannelBridge.connect()` is called. Telegram polling therefore is not started until the SessionStore constructor has completed, when the channel bridge construction path succeeds.

### Component database ownership

| Database | Owner/initializer |
|---|---|
| `/home/doron/.openjarvis/sessions.db` | `SessionStore` in `src/openjarvis/server/session_store.py` |
| `/home/doron/.openjarvis/memory.db` | SQLite memory backend |
| `/home/doron/.openjarvis/knowledge.db` | Knowledge/storage backend |
| `/home/doron/.openjarvis/approvals.db` | `ApprovalStore` |
| `/home/doron/.openjarvis/agents.db` | `AgentManager` |
| `/home/doron/.openjarvis/traces.db` | `TraceStore` |
| `/home/doron/.openjarvis/telemetry.db` | `TelemetryStore` |
| `/home/doron/.openjarvis/audit.db` | Security/audit subsystem |
| `/home/doron/.openjarvis/digest.db` | Digest subsystem |

### Automatic migration behavior

`SessionStore.__init__()` calls `_create_tables()` at `src/openjarvis/server/session_store.py:271-287`.

The migration is:

- Additive where possible.
- `CREATE TABLE IF NOT EXISTS`.
- `CREATE INDEX IF NOT EXISTS`.
- `ALTER TABLE ... ADD COLUMN` for older notification/session/ledger schemas.
- Idempotent for tables, indexes, and missing columns.
- `check_same_thread=False` with a process/thread reentrant lock.
- Committed after the main table/column work and again after each recovery/housekeeping phase.

The main migration needed by the current intended code is creation of:

- `channel_request_jobs`
- `idx_channel_request_jobs_state`
- `idx_channel_request_jobs_deadline`

The SessionStore startup also creates/upgrades:

- `channel_delivery_ledger`
- `idx_delivery_ledger_state`
- `idx_delivery_ledger_update`
- Notification columns `requester_id`, `owner_id`, `process_id`, and `send_attempted`

The live database lacks `channel_request_jobs`; its existing ledger, notification, session, and update-receipt tables are present.

### Transaction and partial-failure behavior

**Read-only verified:**

- `_create_tables()` uses `executescript()`, followed by additive `ALTER TABLE` checks and explicit commits.
- `_create_delivery_ledger()` uses individual DDL statements and an explicit commit.
- Migration is not one encompassing explicit transaction around every DDL operation.
- A failure in `_create_tables()` can leave earlier statements/objects created by the script.
- The outer channel setup catch in `serve.py` catches `ChannelBridge` initialization exceptions and logs it at debug level; a failed channel init can leave `channel_bridge` unset, so Telegram polling is skipped rather than raising the whole server process.
- HTTP startup can continue as a server while channel startup is skipped.

**Inferred:**

- On an orderly migration to current disk code, a missing `channel_request_jobs` table should be created safely because it is a new table with `IF NOT EXISTS`.
- Partial migration failure followed by retry should be mostly idempotent.
- No explicit pre-poller schema verification method was found.

### Concurrent startup instances

The daemon start path serializes launcher PID/state under a lock and refuses a second server start if the existing PID is alive. Direct `jarvis serve` invocations do not appear to share the same daemon PID gate.

Across processes:

- SQLite DDL uses SQLite locking and should serialize writes.
- Concurrent startup of two processes can race additive column detection.
- Two Telegram processes can both initialize and later conflict at Telegram with 409.
- Telegram duplicate poller protection is therefore both adapter-local and Telegram-level.

### Migration safety assessment

**Read-only verified:** `sessions.db` passes `PRAGMA quick_check`.

**Read-only verified:** The current database contains compatible existing schemas and no locked/invalid state observed.

**Inferred safe upgrade:** The current startup migration appears capable of upgrading the missing table and indexes because the missing objects are additive.

**Unknown/not proven:** A migration completed under an actual concurrent-process restart was not tested; no startup migration was executed on production data.

**Required before restart:** backup/copy of `sessions.db` and WAL/SHM state is a separate approval-required prerequisite because no database backup mechanism was found in the startup path.

## 4. Database consistency

### `sessions.db`

**Live/read-only verified:**

- Absolute path: `/home/doron/.openjarvis/sessions.db`
- Size: `131072` bytes
- Journal mode: `delete`
- Schema version: `21`
- Quick check: `ok`
- It is open by PID `1319592`.
- `channel_delivery_ledger`: `35` rows
- `channel_notification_deliveries`: `3` rows
- `channel_update_receipts`: `96` rows
- `channel_sessions`: `2` rows
- `channel_request_jobs`: absent

Relevant delivery ledger counts:

- `delivered`: `35`
- `unresolved`: `0`
- `interrupted`: `0`
- `delivery_unknown`: `0`

Relevant notification state:

- `sent`: `3`
- `pending`: `0`
- `failed`: `0`

### SessionStore schema reconciliation

**Read-only verified:** The current `_create_tables()` schema expects `channel_request_jobs` and defines two indexes.

**Read-only verified:** The live database already has:

- `channel_update_receipts(channel_type, update_id)`
- `idx_update_receipts_created_at`
- `channel_notification_deliveries`
- `idx_notification_deliveries_status`
- `channel_sessions`
- `idx_sessions_updated_at`
- delivery ledger and indexes

No foreign keys are required by the channel/job schema. Primary keys and compare-and-swap UPDATE predicates provide the relevant uniqueness/terminal-state consistency.

### WAL/SHM assumptions

The live `sessions.db` is in `delete` journal mode and has no WAL/SHM sidecars. The implementation opens it with the default SQLite connection and uses `RLock` plus explicit `commit()` boundaries. It is compatible with the current `delete`-journal database.

Other relevant databases use WAL/SHM where applicable, and all checked database quick checks passed.

### Backup and recovery

**Read-only verified:** No automatic SQLite backup or restore path for `sessions.db` was found in startup code.

Credential recovery has a separate backup mechanism, but that is not a database backup mechanism.

## 5. Telegram NetworkError diagnosis

### Current-process NetworkErrors

**Live/log read-only verified:** PID `1319592` recorded four network failures:

- `2026-12-21 03:11:20 UTC`: `Bad Gateway`, counter `1`
- `2026-12-21 03:11:21 UTC`: `Bad Gateway`, counter `2`
- `2026-12-21 03:11:23 UTC`: `Bad Gateway`, counter `3`
- `2026-12-21 09:16:43 UTC`: `httpx.ReadError`, counter `4`

Three events occurred in one burst and were separated by 1-2 seconds. The fourth occurred later.

### Older-process entries

**Read-only verified:** Two additional `NetworkError` entries were found for the old PID `751475`:

- `2026-12-20 23:51:11`
- `2026-12-20 23:52:43`

These do not belong to the four recorded in PID `1319592` diagnostics.

### Transient versus persistent

**Live verified:** The current channel is now marked `connected`.

**Live verified:** The current poll diagnostic has:

- `consecutive_conflicts: 0`
- `conflict_count: 0`
- `poll_errors: 4`
- Last poll error: `httpx.ReadError`

**Inferred:** The events were transient, because the poller remains connected and no persistent conflict or poll-loop failure was recorded. This is not direct proof that Telegram updates continued without a loss window.

### Retry/backoff behavior

The PTB network loop owns retry/backoff. The adapter records failures and does not install its own restart loop.

Source behavior:

- Backoff starts at `1s`.
- Increases by `1.5x`.
- Caps at `30s`.
- Conflicts are escalated after five consecutive conflicts.
- Updates reset the consecutive conflict streak.

**Offline test verified:** bounded backoff and conflict escalation tests pass.

### Health-state transitions

The adapter status can be `CONNECTED` even after polling errors. A poll-loop exception may set `ERROR`, but one may remain connected if PTB internally retries or the listener status was not reclassified. The polling diagnostic callback does not itself set status.

**Inferred risk:** A silently failed PTB lifecycle can remain represented differently depending on whether the callback or `poll_loop` exception executes. The current status is connected and no poll-loop-failed event is present.

### Offset and receipt consistency

`drop_pending_updates=False` preserves pending updates across starts.

PTB owns Telegram offset recovery internally.

Local update deduplication uses:

- In-memory update-ID FIFO of `10000` IDs.
- Durable `channel_update_receipts` primary key.
- A 7-day cleanup rule.

**Unknown:** Telegram-side offset position was not queried, as prohibited.

## 6. 120/300 deadline correctness

### Call path

Inbound Telegram update:

1. `TelegramChannel._process_update()`
2. Authorization and update duplicate claim
3. Durable update receipt callback
4. Session lock and handler dispatch
5. `ChannelBridge._on_channel_message()`
6. `_handle_chat()`
7. `_handle_chat_impl()` or request agent/system
8. 4-worker channel request executor
9. 300-second outer request context
10. Ollama or tool execution
11. Result formatting
12. session/history append
13. notification enqueue
14. notification queue drain
15. Telegram adapter send

Relevant call sites:

- `telegram.py:1525-1605`
- `channel_bridge.py:3515-3750`
- `channel_bridge.py:3809-4040`
- `request_context.py:329-399`
- `system/orchestrator.py:618-775`
- `engine/ollama.py:125-155,211-216,347-480`

### 120-second initial budget

The initial future wait is exactly `_INITIAL_TELEGRAM_RESPONSE_SECONDS = 120.0`.

The 120-second wait starts after submission to `_channel_request_executor`.

It includes:

- Queue waiting.
- Worker scheduling.
- Model loading.
- Model generation.
- Tool execution.
- Response formatting before `future.result()` returns.

It includes Telegram delivery only partially: delivery happens after the future returns and is outside the `future.result(timeout=120)` call. For a fast completion, `_on_channel_message()` sends the result after the future wait. The initial 120-second progress path also includes notification sending asynchronously only as a separate queue item.

Therefore the 120-second budget is a response-generation window, not an absolute guarantee that Telegram send API confirmation completes within 120 seconds.

### 300-second absolute deadline

The deadline is set at inbound channel handling with:

`deadline_at = time.time() + _MAX_LONG_REQUEST_SECONDS`

It is installed in `request_context(deadline_timeout=300)`, and nested contexts use `min(active_deadline, child_deadline)`.

**Offline test verified:** nested request context preserves the 300-second parent deadline.

**Inferred:** Nested operations cannot extend the deadline because `_execution_deadline` is clipped to the earliest active deadline.

Retries and context recreation are bounded by the remaining deadline in direct generation and tool execution.

### Late/publication races

Completion and timeout use the channel-job state and SQLite CAS.

The `_expire_channel_request()` timer removes state, sets the cooperative cancel event, cancels the future, and performs a timed-out CAS transition.

Completion callback checks wall-clock time and then CAS-transitions the job to completed.

Late assistant history is guarded by `_append_channel_assistant_if_active()`, which rechecks time and CAS state before append.

Queue and model/tool work are capped by the shared deadline.

**Offline test verified:** timeout, cancellation, late-result suppression, completion/dedup, and close races pass isolated tests.

**Potential race/inference:** Completion and timeout are not one SQLite transaction with wall-clock deadline. A completion CAS that wins just after wall-clock expiry, in the narrow race before `_expire_channel_request()` or before callback checks, could mark completion and append a result. The implementation has multiple rechecks and state/CAS guards intended to make this terminal; offline tests do not prove a physically exact 300-second edge race.

No evidence of a normal path that can intentionally extend the parent deadline beyond 300 seconds was found.

## 7. Worker and queue saturation

### Limits

**Read-only verified:**

- Telegram listener handler semaphore: `8`
- Long-request workers: `4`
- Long-request active-request limit: `12`
- Long-request pending queue: `8` in `_BoundedToolRunner`
- Tool/HA process-wide workers: `8`
- Tool pending queue: `8`

The active count and pending queue are separate:

- `_channel_request_states` has a hard active limit of `12`.
- `_BoundedToolRunner` has `4` running workers and `8` pending slots.

This means `12` active channel requests may exist while only `4` execute and `8` can wait.

### Overload

Before submission, `_handle_chat()` checks `_closing` or active state count `>=12` and returns a localized overload response.

The same check exists in the submission lock.

Runtime submission can also reject with `None` or `RuntimeError` for runner exhaustion; this path records cancellation and returns overload.

**Offline test verified:** bounded saturation and repeated saturation recovery pass.

**Offline test verified:** close cancels active futures and queued states.

**Offline test verified:** shutdown is idempotent.

### Permanently blocked third-party calls

Python thread cancellation cannot stop an already-running function.

The tool runner uses daemon threads and cooperative cancellation events.

Shutdown waits bounded by `1` second for channel futures and `1` second for running tool work.

An uncooperative third-party call can remain alive in a daemon worker, but it is bounded to the configured worker count and cannot create unbounded fresh executors.

**Unknown/live:** actual live thread utilization and queue depth are not exposed by the status endpoint.

## 8. Model runtime and latency

**Live verified:** Ollama is reachable, `/api/tags` succeeds, and `qwen3.5:4b` is installed.

**Live verified:** `/api/ps` reports no resident/running model.

**Read-only verified:**

- Ollama HTTP/streaming engine timeout: `300s`.
- Channel Ollama request timeout: `120s`.
- Outer channel request: `300s`.
- Context size: `8192` from `JARVIS_NUM_CTX`.
- Default keep-alive: `30m`.
- Thinking disabled unless explicitly enabled.
- Streaming timeout is propagated from request context.
- Direct generation timeout is the remaining execution deadline.

Model loading is included in the 300-second absolute deadline and is part of the 120-second initial model-generation window.

No live warmup or generation was performed.

## 9. Delivery and crash consistency

### Notification transitions

**Read-only verified:** notification state is `pending`, `sent`, or `failed`, with `attempts`, `send_attempted`, `next_attempt_at`, recipient, requester, owner, and process ID.

Maximum notification attempts: `3`.

Unknown outcomes are terminalized as `failed` with attempts exhausted and are never retried.

### Crash points

| Crash point | Implementation behavior |
|---|---|
| Before notification enqueue | Delivery ledger stays non-terminal and startup recovery marks it interrupted; notice is queued |
| After enqueue, before send | Notification remains `pending`; startup rebinding/retry can resume if process ownership permits |
| Immediately before adapter call | `send_attempted` fence should prevent blind replay; ambiguous outcome treatment applies |
| During adapter call | Send attempt row prevents blind retry |
| Telegram accepted, local confirmation lost | Ambiguous `delivery_unknown`; no blind resend |
| During final ledger update | CAS/transaction and startup recovery resolve or fence state |

### Deduplication

- Progress key: `long-progress:<correlation_id>`
- Final key: `long-result:<correlation_id>`
- Telegram update receipt: `(channel_type, update_id)`
- Notification insert: `dedup_key PRIMARY KEY`
- Delivery ledger: `(channel_type, correlation_id)`

**Offline test verified:** notification send attempt fencing, unknown delivery outcome, progress/result dedup, update duplicate receipt, restart recovery, and crash behavior pass isolated tests.

### Possible outcomes

- Lost notification: possible if Telegram accepted a message but the process lost the confirmation and classified the send as unknown; the implementation intentionally does not resend.
- Duplicate reply: prevented by state CAS and send-fencing in normal and crash paths.
- Incorrect terminal state: the narrow completion/timeout wall-clock race is the most significant remaining edge, but no live or isolated exact-boundary race was identified in the test evidence.

## 10. Security and household isolation

### Private and group chat authorization

**Read-only verified:**

- Private chats fail closed unless explicit chat or sender allowlist exists.
- Group/supergroup/channel chats require explicit sender allowlist.
- Live config: one chat allowlist, no separate sender/user allowlist.
- Group inbound remains rejected.

### Identity and session separation

Telegram principal identity is derived from sender and chat.

Session keys separate sender and chat.

Notification destinations are bound to chat/requester/owner/process values.

Shared/synthetic principals are refused for personal data and notification paths.

### Approval security

T2 and T3 writes require human approval.

Approval states use payload digests, requester/chat ownership, TTL, CAS leases, and terminal outcomes.

Approved execution uses a one-attempt lease. Concurrent/replay callers cannot both claim it.

No live HA or tool execution was performed.

### Secret redaction

Telegram token redaction is installed on Telegram and HTTPX logger paths.

Structured Telegram logs record stages, sanitized correlation IDs, lengths, and error classes, not message bodies or full chat IDs.

## 11. Observability and diagnostics

### Safely available now

- `/health`
- `/v1/channels/status` with API key
- Channel `connected/connecting/error/disconnected` status
- Poll error count
- Conflict count/consecutive conflict
- Last conflict/error timestamps
- Delivery ledger counts
- Unresolved delivery ledger count
- Process identity through `/proc`
- Journal Telegram poll errors
- SQLite quick check and table/count inspection

### Missing or weak diagnostics

- Runtime code version/loaded source hash
- Active channel request count
- Queued channel request count
- Channel worker running count
- Tool runner running/queue count
- Exact per-request deadline/cancel state
- Notification row attempt state in a secret-free status route
- Last Ollama latency/failure
- Ollama resident-model state from OpenJarvis itself
- Migration status/version specific to `sessions.db`
- Startup migration failure status
- Concurrent poller/port ownership in a public status route

The delivery diagnostics do not expose request jobs or queue depth.

## 12. Test evidence matrix

### Isolated offline suite executed

Command scope:

- `tests/server/test_telegram_long_request_lifecycle.py`
- `tests/server/test_telegram_crash_recovery.py`
- `tests/server/test_telegram_restart_recovery.py`
- `tests/server/test_delivery_ledger.py`
- `tests/channels/test_telegram_conflict.py`
- `tests/channels/test_telegram_delivery_semantics.py`
- `tests/channels/test_telegram_reliability.py`

Result:

- `364 passed`
- `3.91 seconds`
- Isolated temp databases and HTTP mocks
- No production database or external Telegram/Ollama API calls

### Critical test mapping

| Behavior | Exact test file(s) | Critical test names | Current disk | Isolated | Live |
|---|---|---|---|---|---|
| 120-second initial response | `tests/server/test_telegram_long_request_lifecycle.py` | `test_completion_before_initial_window_is_returned_directly`, `test_progress_at_initial_window_and_late_completion_use_queue_dedup` | Executed | Yes | No |
| 300-second timeout | `tests/server/test_telegram_long_request_lifecycle.py` | `test_absolute_300_style_timeout_marks_failed_and_queues_final` | Executed | Yes | No |
| Progress/result dedup | `tests/server/test_telegram_long_request_lifecycle.py` | `test_progress_notification_deduplicates_by_correlation_id`, `test_delivered_result_notification_is_not_replayed` | Executed | Yes | No |
| Cancellation/late suppression | `tests/server/test_telegram_long_request_lifecycle.py` | `test_user_cancellation_sets_cancel_event_and_terminal_state`, `test_late_worker_result_is_not_appended_after_cancellation` | Executed | Yes | No |
| Worker saturation | `tests/server/test_telegram_long_request_lifecycle.py` | `test_bounded_active_queue_returns_overload`, `test_repeated_saturation_recovers_without_thread_growth` | Executed | Yes | No |
| Nested deadlines | `tests/server/test_telegram_long_request_lifecycle.py` | `test_nested_request_context_preserves_300_second_deadline` | Executed | Yes | No |
| Crash recovery | `tests/server/test_telegram_crash_recovery.py`, `test_telegram_restart_recovery.py` | Crash/restart suite names listed in source | Executed | Yes | No |
| Unknown delivery outcome | `tests/channels/test_telegram_delivery_semantics.py` | `test_read_timeout_is_never_automatically_resent`, `test_partial_delivery_is_unknown_with_the_accepted_chunk_count` | Executed | Yes | No |
| Duplicate updates | `tests/server/test_telegram_restart_recovery.py`, `tests/channels/test_telegram_reliability.py` | `test_duplicate_update_after_restart_is_not_answered_twice`, `test_duplicate_update_is_dispatched_once` | Executed | Yes | No |
| Poller conflicts | `tests/channels/test_telegram_conflict.py` | `test_conflicts_are_counted_and_the_class_is_exposed`, `test_no_restart_logic_is_triggered_by_a_conflict` | Executed | Yes | No |
| Delivery ledger migration | `tests/server/test_delivery_ledger.py` | `test_database_without_the_ledger_is_upgraded_in_place`, `test_ledger_table_from_an_older_build_gains_missing_columns` | Executed | Yes | No |
| Database job migration | `tests/server/test_telegram_long_request_lifecycle.py` | `test_reused_update_id_replaces_terminal_channel_job`, `test_restart_marks_active_job_interrupted` | Executed | Yes | No |

No test of the exact live process or production database was run.

## 13. Restart and migration prerequisites

Before restart:

1. Preserve all current files and database files.
2. Obtain explicit approval for an approved migration/backup action.
3. Stop by the approved service mechanism only after approval.
4. Back up `sessions.db` plus its WAL/SHM sidecars if any.
5. Restart exactly one server instance.
6. Confirm the new PID, branch/HEAD, Python executable, editable source path, and port owner.
7. Confirm startup `SessionStore` created:
   - `channel_request_jobs`
   - state/deadline indexes
   - notification migration columns
   - delivery ledger migration columns
8. Run read-only quick check and schema verification after restart.
9. Confirm one Telegram poller is connected and no conflict streak exists.
10. Confirm Ollama availability and model residency separately.
11. Run only isolated offline tests before any Telegram API/live test.

## 14. Critical/high/medium/low findings

### Critical

| ID | Evidence | Finding |
|---|---|---|
| C-01 | Live verified + read-only | PID `1319592` predates current 120/300 source/PYC updates and is not proven to run them |
| C-02 | Read-only verified | `channel_request_jobs` is absent from the live database snapshot |
| C-03 | Offline test verified; live unknown | 120/300 behavior passed isolated tests but has not been verified live |

### High

| ID | Evidence | Finding |
|---|---|---|
| H-01 | Inferred | Migration is additive and mostly idempotent, but partial-failure/concurrent-start behavior is not explicitly verified |
| H-02 | Live/log read-only | Current poller recorded four network failures; recovery was successful but offset continuity is unknown |
| H-03 | Inferred | No exact 300-second completion/timeout race test proves the edge-boundary winner |
| H-04 | Read-only verified | No automatic database backup mechanism was found |

### Medium

| ID | Evidence | Finding |
|---|---|---|
| M-01 | Live verified | Channel status exposes poll/ledger data but not active requests, queue depth, worker utilization, or request deadlines |
| M-02 | Live verified | One chat allowlist is configured; group sender authorization is not configured and groups fail closed |
| M-03 | Live verified | `qwen3.5:4b` is available but not resident |
| M-04 | Offline test verified | Worker saturation behavior is covered, but live queue depth is unobservable |

### Low

| ID | Evidence | Finding |
|---|---|---|
| L-01 | Read-only | No explicit runtime loaded-source or code-version diagnostic |
| L-02 | Read-only | No OpenJarvis-level migration schema version endpoint |
| L-03 | Read-only | No last-Ollama-failure/latency status in channel diagnostics |

## 15. Exact actions requiring separate approval

- Restart or reload PID `1319592`.
- Stop or start the systemd user server.
- Start or stop a Telegram poller.
- Perform or verify any SQLite migration.
- Create a database backup or copy SQLite/WAL/SHM files.
- Modify configuration or source files.
- Warm or change the Ollama model.
- Invoke Telegram API methods or retrieve Telegram updates.
- Execute a live Home Assistant or tool operation.
- Perform Telegram Live E2E testing.

No restart, migration, Telegram API call, model generation, or live test was performed during this audit.
