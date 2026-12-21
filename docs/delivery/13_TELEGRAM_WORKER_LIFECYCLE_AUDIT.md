# Telegram Worker Lifecycle and Shutdown Audit

**Date:** 2026-12-21
**Repository:** `/home/doron/OpenJarvis`
**Branch:** `feature/reuse-first-capability-upgrade`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Model:** `qwen3.5:4b`
**Executive status:** **READY WITH LIMITATIONS**

## 1. Actual Repository State

- HEAD is unchanged at `b2fc53cd62426b518ea62bd5efb9c43fe1718602`.
- Branch is `feature/reuse-first-capability-upgrade`.
- Tracked modified files: `116`.
- Untracked files: `11`.
- Staged files: `0`.
- Existing stash: one entry preserved at `stash@{0}`.
- No commit, push, merge, rebase, reset, clean, deployment, restart,
  Telegram poller start, Telegram send, live HA operation or live
  fault injection was performed.

## 2. Worker Architecture

### Telegram request pool

- Bounded daemon runner:
  - `4` live workers.
  - `8` queued submissions.
  - `12` maximum active Telegram channel requests.
- A 13th Telegram request receives an explicit overload reply.
- `Future.cancel()` is used for queued work; running work cannot be force-killed.
- The initial Telegram wait remains 120 seconds.
- The absolute Telegram continuation deadline remains 300 seconds.

### Tool pool

- Generic tool runner:
  - `8` live daemon workers.
  - `8` bounded pending submissions.
- A saturated tool call receives an explicit capacity-exhausted result.
- Queued work whose execution deadline expired is not executed.
- Running tool work receives a cooperative cancellation Event but may ignore it.

### Home Assistant pool

- Shared HA tool runner:
  - `4` live daemon workers.
  - `8` bounded pending submissions.
- HA tools reuse an outer cancellation Event through request context where
  possible.

### Research

- Search and clarification no longer create fresh unbounded daemon threads.
- They submit through the existing bounded tool runner and respect the shared
  execution deadline/cancel Event.

## 3. Blocking Operations

The following operations can ignore cooperative cancellation:

- Ollama/model HTTP calls that remain blocked in the engine/thread.
- MCP HTTP or stdio initialization and request I/O.
- Home Assistant HTTP/API calls.
- Shell/process execution until its own polling/deadline path exits.
- Third-party Python code that blocks without reading the cancellation Event.
- Search/clarification handlers that ignore `cancel_event` and `deadline`.

OpenJarvis limits their number and queue, discards late results, and lets
daemon workers finish or exit with process shutdown. It does not use forced
thread termination.

## 4. Shutdown Behavior

- Channel shutdown cancels queued futures and signals running cancellation
  Events.
- Channel close waits at most `1` second for channel futures.
- Startup maintenance is joined for at most `1` second.
- Notification draining waits at most `2` seconds for its lock.
- SQLite is closed only when drain lock acquisition succeeds.
- Tool and HA runners receive shutdown and bounded running waits.
- App startup restarts runners and a closed ChannelBridge/session-store when
  a closed lifespan is detected.
- Repeated close calls are idempotent.

The hard limitation is that a permanently blocked Python thread cannot be
force-terminated. The implementation makes it daemon/bounded and ensures it
cannot publish a late result or start queued work after expiry.

## 5. Deterministic Verification

New/updated tests cover:

- full 12-active Telegram saturation and overload;
- tool/HA pool saturation and capacity exhaustion;
- queued work discarded after deadline;
- running cancellation Event;
- late worker completion;
- worker recovery and repeated saturation cycles;
- repeated/idempotent channel shutdown;
- SQLite access after shutdown;
- MCP cache/client restart;
- Research search/clarify cancellation;
- nested 120/300 deadline propagation;
- text and textless update receipt;
- Telegram crash/restart and notification retry fences.

Final evidence:

- Combined worker/Telegram/MCP/HA suite: `626` passed.
- Tool timeout suite: `16` passed.
- Research loop suite: `32` passed.
- HA/SmartHome suite: `45` passed.
- MCP cache suite: `17` passed.
- Telegram lifecycle suite: `22` passed.
- Telegram ledger/crash/recovery suite: `194` passed.
- Full `tests/server` suite: `1945` passed.
- Full server known failures: `2`
  - `test_slow_local_discovery_keeps_health_endpoint_responsive[False]`
  - `test_slow_local_discovery_keeps_health_endpoint_responsive[True]`
- Both known failures reproduce in isolation and are unrelated to worker
  lifecycle or Telegram.
- Python compilation passed.
- `git diff --check` passed.

## 6. Independent Reviewer Findings

The final read-only review found and closed or bounded:

- runner submit/shutdown race;
- app/channel SQLite close race;
- running worker cancellation;
- MCP cache/client restart reuse;
- overload persisted-job terminalization;
- timeout completion/cancellation CAS;
- late assistant append after terminalization;
- research fresh-thread replacement;
- outer cancellation Event replacement;
- memory cleanup and runner settlement.

Remaining hard limitation:

- no Python-level API can force-stop a truly uncooperative thread. OpenJarvis
  prevents unbounded growth, queued execution after expiry and late publication,
  but cannot guarantee that arbitrary third-party code physically exits.

## 7. Live-Readiness Result

**READY WITH LIMITATIONS** for separately authorized controlled live
verification.

No live Telegram, live HA, production restart or live fault injection has been
performed.

## 8. Live Actions Requiring Approval

1. Start or restart Telegram polling.
2. Send live Telegram test messages.
3. Trigger Telegram progress/final/timeout scenarios.
4. Use `/cancel` against a live running request.
5. Re-deliver/duplicate live Telegram updates.
6. Trigger live 429 or temporary send failures.
7. Restart the production service during an active request.
8. Perform live Home Assistant operations.

## 9. Post-Review Closeout

The final post-fix review closed the remaining worker/state races:

- submit and shutdown are serialized under the bounded runner lock;
- running-future cancellation Events are stored separately from context
  objects and signaled during shutdown;
- Telegram completion/cancel/timeout side effects are gated by terminal CAS;
- overload rejection terminalizes the delivery/request when the race is
  detected after persistence;
- app startup restarts runners and reconnects a closed ChannelBridge;
- MCP cache/preloaded tools are invalidated on shutdown restart;
- Home Assistant and nested research operations receive the outer cancel
  context;
- SessionStore close remains under `_db_locked`;
- repeated app lifespans and bounded runner restarts are tested.
