# Telegram Runtime Readiness Audit

**Audit date:** 2026-12-21  
**Repository:** `/home/doron/OpenJarvis`  
**Expected branch:** `feature/reuse-first-capability-upgrade`  
**Reported HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`  
**Reported runtime PID:** `1319592`  
**Model:** `qwen3.5:4b`

## Executive readiness verdict

**NOT READY**

Controlled Telegram Live E2E testing is not ready. The live process is healthy at the basic liveness and existing delivery-ledger level, but the runtime code and current disk state are not proven to match, and the current disk implementation of the 120/300-second lifecycle is absent from the running process state.

## 1. Runtime identity and code integrity

### Verified live process

- PID: `1319592`
- Executable: `/home/doron/.local/share/uv/python/cpython-3.13.18-linux-x86_64-gnu/bin/python3.13`
- Command: `/home/doron/OpenJarvis/.venv/bin/python /home/doron/OpenJarvis/.venv/bin/jarvis serve --host 127.0.0.1 --port 8000`
- Working directory: `/home/doron/OpenJarvis`
- Virtual environment: `/home/doron/OpenJarvis/.venv`
- Editable OpenJarvis install: `/home/doron/OpenJarvis/src`
- Process start: 2026-12-20 21:53:06 UTC
- Parent: systemd user service, PID `1779`
- State: sleeping
- Threads: `19`
- RSS: approximately `127-130 MiB`
- Open file descriptors: `44`
- CPU: mostly idle during the audit
- Port `8000`: owned by PID `1319592`; listening on loopback only

### Git and worktree

- Branch: `feature/reuse-first-capability-upgrade`
- HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Working tree: heavily modified
- Head matches the reported repository state.
- The relevant files have uncommitted disk changes, including:
  - `src/openjarvis/channels/telegram.py`
  - `src/openjarvis/server/channel_bridge.py`
  - `src/openjarvis/server/session_store.py`
  - `src/openjarvis/cli/serve.py`

### Code-integrity conclusion

The process is an editable install from the repository, but that does not prove it loaded the latest disk files.

The process started on 2026-12-20. Current source and Python bytecode for the 120/300 lifecycle are dated 2026-12-21 and postdate process startup. Therefore:

- Disk code is not proven to be loaded by PID `1319592`.
- Git HEAD is not evidence of loaded code.
- The running process may represent the older implementation in memory.
- A restart would be required to establish runtime/disk consistency, but restarting was not performed.

## 2. Telegram polling and lifecycle

### Poller ownership

- PID `1319592` owns a single visible Jarvis server process and one Telegram listener lifecycle.
- No sibling Jarvis/Telegram poller process was visible.
- A separate MCP transport child was visible:
  - PID `1319696`
  - `python -m openjarvis.mcp.israel_transport`
- No second polling process or second `getUpdates` consumer was visible locally.

### Verified live status

The authenticated local channel-status surface reports:

- Channel status: `connected`
- Poll errors: `4`
- Conflict count: `0`
- Consecutive conflicts: `0`
- Last poll error class: `NetworkError`
- Poll backoff cap: `30 seconds`

### Implemented polling behavior

The Telegram adapter implementation provides:

- One listener thread per channel instance.
- Duplicate `connect()` calls ignored while the listener is alive.
- `drop_pending_updates=False`.
- FIFO duplicate-update memory with a `10000` update-ID limit.
- A semaphore of `8` concurrent update handlers.
- Per-sender/chat/session locks.
- Python-Telegram-Bot conflict and network error callback handling.
- 409 conflict escalation after five consecutive conflicts.
- PTB-owned polling backoff, capped at 30 seconds.
- No automatic poller restart on conflict.
- Fail-close authorization before session writes or dispatch.

### Authorization

The live configuration has:

- Telegram enabled.
- One allowed chat configured.
- No allowed Telegram user list.
- No separately configured allowed sender list.

Evidence from the implementation:

- Private chats fail closed unless an explicit chat or sender allowlist is configured.
- Group, supergroup, and channel updates require an explicit sender allowlist.
- Outbound delivery is restricted to allowed chats/users/senders.
- The current configuration allows private-chat access but does not authorize group access.

### Update persistence and recovery

`channel_update_receipts` is present in `sessions.db`, with `96` rows. The implementation also provides:

- Durable update receipt before session locking.
- Atomic duplicate claim by update ID.
- A 7-day update receipt cleanup window.
- No replay of original inbound work after a process crash.

## 3. Telegram 120/300-second lifecycle

### Implemented in current disk source

Current disk source defines:

- Initial Telegram response budget: `120 seconds`
- Absolute request deadline: `300 seconds`
- Long-request worker limit: `4`
- Maximum active channel requests: `12`
- Pending queue capacity: `8` in the bounded runner
- A 300-second outer execution context
- One progress notification dedup key per correlation ID
- One final-result dedup key per correlation ID
- Cooperative cancellation events
- Terminal `timed_out` and `cancelled` states
- Compare-and-swap transitions in SQLite
- Suppression of late assistant history and late result publication
- Nested execution deadlines preserve the earliest active deadline
- Crash recovery never replays original inbound work

Relevant call sites:

- `_handle_chat()` in `src/openjarvis/server/channel_bridge.py`
- `_handle_chat_impl()` in `src/openjarvis/server/channel_bridge.py`
- `_expire_channel_request()`
- `_cancel_channel_request()`
- `_on_channel_request_done()`
- `_append_channel_assistant_if_active()`
- `_channel_request_accepting_result()`
- `_queue_long_request_progress()`
- `_queue_long_request_result()`
- `SessionStore.begin_channel_request()`
- `SessionStore.advance_channel_request()`
- `SessionStore.mark_channel_requests_interrupted()`
- `request_context()` and `execution_deadline()` in `src/openjarvis/tools/request_context.py`

### Live/runtime verification status

Not live-verified because:

- The process started before the current source/PYC updates.
- `channel_request_jobs` is absent from the database opened by the live process.
- No live controlled update was sent.
- Runtime memory contents could not be inspected from Python source identity alone.

### Evidence classification

- **Verified through read-only local inspection:** constants and call sites exist on disk.
- **Verified through isolated offline tests only:** lifecycle tests exist but were not run against production.
- **Not live-verified:** active 120-second result, 300-second deadline, progress dedup, cancellation, worker saturation, nested deadlines, and late-result suppression.

## 4. SQLite and persistence reconciliation

### `sessions.db`

Sanitized path:

- `/home/doron/.openjarvis/sessions.db`

Properties:

- Exists: yes
- Size: `131072` bytes
- Journal mode: `delete`
- User/schema version: `21`
- Quick check: `ok`
- It is open by PID `1319592`.

Relevant tables:

- `channel_delivery_ledger`: `35` rows
- `channel_notification_deliveries`: `3` rows
- `channel_update_receipts`: `96` rows
- `channel_sessions`: `2` rows
- `sessions`: `0` rows

Relevant ledger state:

- `delivered: 35`
- All remaining delivery states: `0`
- Notification rows: `3`, all `sent`
- No pending or unresolved notification rows

Missing from this database:

- `channel_request_jobs`
- Its indexes

This explains the previously reported missing table: the running process/database state predates or does not match the current `SessionStore._create_tables()` implementation. The current disk implementation creates `channel_request_jobs`, but the live database snapshot has no such table.

### Other open databases

| Database | Live process/sidecar evidence | Quick check | Relevance |
|---|---|---|---|
| `/home/doron/.openjarvis/agents.db` | WAL/SHM present | `ok` | Agent manager state |
| `/home/doron/.openjarvis/approvals.db` | WAL/SHM present | `ok` | Pending actions and approvals |
| `/home/doron/.openjarvis/audit.db` | No WAL sidecar | `ok` | Security events |
| `/home/doron/.openjarvis/digest.db` | WAL/SHM present | `ok` | Digest state |
| `/home/doron/.openjarvis/memory.db` | No sidecar | `ok` | SQLite memory |
| `/home/doron/.openjarvis/knowledge.db` | WAL/SHM present | `ok` | Knowledge storage |
| `/home/doron/.openjarvis/telemetry.db` | WAL/SHM present | `ok` | Telemetry |
| `/home/doron/.openjarvis/traces.db` | WAL/SHM present | `ok` | Request traces |

No SQLite quick-check failure was observed.

## 5. Notification and delivery reliability

### Implemented lifecycle

The implementation defines:

- `pending`
- `sent`
- `failed`
- Telegram `send_attempted`
- Definite delivery failure
- Ambiguous `delivery_unknown`
- Unknown-send fence to prevent blind retry
- Maximum `3` notification attempts
- Notification status/attempt and next-attempt indexes
- Retry backoff bounded by the implementation
- Correlation-ID-based progress/result dedup keys
- Process-ID ownership and requester/chat/owner binding

### Delivery ledger

The live ledger currently shows:

- `35` delivered
- `0` unresolved
- `0` processing
- `0` received
- `0` interrupted
- `0` delivery unknown
- `0` reply-generated

This is a healthy historical snapshot, but it does not validate the absent `channel_request_jobs` lifecycle or future crash behavior.

### Crash recovery behavior in disk code

- `received`/`processing` rows become interrupted and receive a resend notice.
- `reply_generated` attempts a single stored-reply resend.
- `send_attempted` becomes `delivery_unknown`; it is never blind-resent.
- Notification send attempts are fenced before the adapter call.
- Original inbound work is never replayed.

### Possible duplicate/lost windows

Ambiguous Telegram send outcomes are deliberately terminal and are not retried, avoiding duplicate sends but allowing lost delivery if Telegram accepted an unknown outcome.

Progress and final notifications use separate dedup keys and destination-binding checks. A crash after the send-request seam is fenced.

## 6. Ollama and model runtime

### Live local evidence

- Ollama API `/api/version`: HTTP `200`
- Ollama `/api/tags`: HTTP `200`
- Available models: `qwen3.5:9b`, `qwen3.5:4b`, `qwen2.5:3b`
- Ollama `/api/ps`: no running models
- Configured server model: `qwen3.5:4b`
- Ollama host: loopback `127.0.0.1:11434`
- `JARVIS_NUM_CTX`: `8192`
- Configured keep-alive/default behavior is defined in disk code, but no `OLLAMA_KEEP_ALIVE` process environment value was present.

No live generation request was made.

### Implemented timeout/error behavior

- Ollama engine default timeout: `300 seconds`
- Current disk ChannelBridge Ollama request timeout: `120 seconds`
- Streaming requests receive propagated timeout/remaining deadline.
- Connection and mid-stream transport failures map to engine connection errors.
- Tool calls may be retried without tools if the model rejects tool schemas.
- No running model is evidence of a loaded resident model, not an outage.

## 7. Worker, tool, and resource boundaries

### Disk implementation

- Long-request pool: `4` workers.
- Long-request active-request limit: `12`.
- Process-wide tool pool: `8` workers.
- Process-wide pending-tool capacity: `8`.
- Queued work that exceeds capacity is rejected.
- Python cannot force-kill already-running functions.
- Queued work is canceled on shutdown.
- Running work receives cooperative cancellation events.
- Late results are blocked by deadline and state checks.
- MCP and Home Assistant operations inherit the request deadline/context.
- Context propagation includes requester, chat, correlation ID, owner, lane, and cancel event.

### Live evidence

- Process is responsive and mostly idle.
- `19` threads.
- `44` open descriptors.
- No SQLite lock issue was observed.
- Queue depths could not be read directly without an API/state mutation.

## 8. Security and authorization

### Verified live-relevant behavior

- Private and group inbound authorization is centralized and fail-close.
- Private chats require an explicit chat or sender allowlist.
- Group/supergroup/channel chats require an explicit sender allowlist.
- Notification recipient, requester, owner, chat, and process are bound.
- Session history is isolated by requester/chat/session keys.
- Telegram bot tokens are registered for log redaction.
- Structured logs avoid message bodies and full chat/requester IDs.
- T2/T3 Home Assistant operations require human approval.
- Approval execution uses a one-action-at-a-time lease.
- Approval outcomes are terminal and not blindly replayed.
- An uncertain/late approved action is conservatively recorded as uncertain.

### Finding

The live Telegram configuration contains only a chat allowlist and no user/sender allowlist. Private-chat access is allowed. Group access is fail-closed. This is appropriate for a personal/household assistant and should not be expanded to public multi-tenant behavior.

## 9. Test coverage and evidence reconciliation

### Offline test coverage present on disk

The repository contains tests for:

- 120-second initial response.
- 300-second absolute deadline.
- Progress/result deduplication.
- Cancellation and late-result suppression.
- Worker saturation and overload recovery.
- Worker/queue shutdown.
- Nested request context and deadline preservation.
- Unknown delivery outcomes.
- Crash and restart recovery.
- Duplicate updates.
- Delivery-ledger migration/schema compatibility.
- Poller conflict, network error, and restart behavior.
- Telegram private/group authorization.
- T2/T3 approval ownership and replay protection.

No offline tests were run.

No tests were run against the production database or external services.

## 10. Findings table

| ID | Severity | Component | Finding | Evidence | Risk | Required action |
|---|---|---|---|---|---|---|
| F-01 | Critical | Runtime code integrity | Live process started before the current 120/300 source/PYC changes and may not have loaded them | Process start 2026-12-20; relevant disk/PYC changes 2026-12-21 | The process may enforce old limits and lack current safeguards | Approval required to restart the server after preserving runtime evidence |
| F-02 | Critical | SQLite migration | `channel_request_jobs` is absent from the live `sessions.db` | Read-only schema inspection | Long-request job lifecycle is not durable/migrateable in the live database | Restart/migration must be approved; verify table and indexes afterward |
| F-03 | Critical | Long-request lifecycle | 120/300 behavior is implemented on disk but not live-verified | Source/call graph and process startup mismatch | Timeout, progress, cancel, and late-result guarantees are unproven live | Restart, migrate, then run isolated offline tests and controlled live test |
| F-04 | High | Telegram poller | Current live channel status has a network poll error history | Local status: `4` poll errors, `0` conflicts | Polling health is degraded or transiently disconnected in the past | Correlate logs and verify Telegram status after restart; do not poll externally during audit |
| F-05 | High | Runtime evidence | Authenticated local status is not sufficient to prove live 120/300 behavior | Status reports connection/ledger only | False-ready conclusion possible | Add or inspect runtime job diagnostics |
| F-06 | Medium | Authorization | Group/supergroup requires an explicit sender allowlist, but only chat allowlist is configured | Sanitized live configuration | Intended private household chat works; groups remain rejected | Confirm that private-only use is intended |
| F-07 | Medium | Ollama | `qwen3.5:4b` is available but no model is resident | Ollama `/api/ps` returned no running model | First real request may incur model-load latency | Use a controlled warmup only after approval |
| F-08 | Medium | Worktree | The worktree is heavily dirty and differs materially from HEAD-era source | Git diff and PYC/source timestamps | Disk/runtime reconciliation is ambiguous | Obtain approval before restart or source restoration |
| F-09 | Medium | Delivery | Unknown-send outcomes prevent blind retry | Delivery semantics in adapter and ledger | Lost notification can remain without duplicate send | Monitor and surface unknown outcomes in controlled test |
| F-10 | Low | Observability | Queue depth and exact live worker counts are not directly exposed by passive inspection | Thread/process evidence only | Saturation could be under-observed | Add or inspect a secret-free runtime diagnostic |

## 11. Unresolved blockers

1. Establish that PID `1319592` has loaded the 120/300 implementation.
2. Confirm `channel_request_jobs` is created and used in the actual runtime database.
3. Verify 120-second progress and 300-second terminal timeout in the live process.
4. Confirm model warmup behavior and first-request latency.
5. Verify Telegram poller health after runtime consistency is established.

## 12. Exact recommended next steps

1. Preserve the current process, files, database state, and worktree.
2. Obtain approval for restart and migration.
3. Restart the server only once, against the current intended branch.
4. Verify the new PID, branch, editable module paths, port owner, and startup logs.
5. Verify `channel_request_jobs`, notification tables, ledger tables, journal mode, and indexes in `sessions.db`.
6. Run isolated offline Telegram lifecycle tests using temporary databases.
7. Warm the model only if approved.
8. Run only a controlled private-chat Telegram Live E2E test.
9. Verify one fast result, one progress result, one timeout, one cancellation, and one duplicate update.
10. Stop live testing immediately on any conflict, absent job table, unknown send, or unexpected duplicate delivery.

## 13. Actions requiring explicit approval

- Restart or reload the running server.
- Start or stop a Telegram poller.
- Perform SQLite migration or table creation.
- Modify configuration or worktree files.
- Warm or change the Ollama model.
- Call Telegram APIs or retrieve Telegram updates.
- Execute a live Home Assistant operation.
- Run Telegram Live E2E testing.
