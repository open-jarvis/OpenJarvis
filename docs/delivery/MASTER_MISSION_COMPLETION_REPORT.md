# OpenJarvis — Master Mission Completion Report

**Date:** 2026-12-19 · **Branch:** `fix/telegram-response-reliability` · **HEAD:** `f8fed2d6` (unchanged)
**Model:** `qwen3.5:4b` (unchanged) · **Nothing committed, pushed, reset, stashed or restarted.**

## 1. Executive status — COMPLETE WITH LIMITATIONS

| Area | Status |
|---|---|
| A. Approval security (G-01) across all routes | **DONE** — unit/integration-tested; read-only live check of the real HA MCP guard |
| B. Home Assistant policy + verified actions | **DONE** (mock/integration-tested); live **writes** intentionally not executed |
| C. Deterministic Hebrew/English routing | **DONE** (unit-tested) |
| D. Utilities, timeouts | **DONE** (unit-tested) |
| E. Explicit memory | **DONE** (unit-tested, per-requester isolation) |
| F. Telegram reliability (adapter, queue, dedupe, diagnostics) | **DONE** at mock level |
| **F. Telegram live inbound → reply for the *current* code** | **LIVE VERIFIED** (see §7) |

## 2. What was implemented and why

**A/B — one server-side policy on every route** (`smart_home/policy.py`, `tools/_stubs.py`)
- `ToolExecutor.execute` now calls `guard_homeassistant_call` for every Home Assistant tool, so agents, REST, managed agents and MCP routes share one decision. Previously the policy was attached only to the Telegram agent; the main REST agent executed `ha_call_write_tool` with no policy.
- Tiers: **T0** reads (any entity, `ha_search`/overview allowed); **T1** allowlisted light/switch/climate on/off and AC temperature **18–28°C** → immediate + readback; **T2** media/cover/fan/scene/any non-allowlisted entity → approval (15 min); **T3** lock/alarm/automation/script/backup/delete/config → approval by explicit id (10 min).
- Write hardening: exact single `entity_id` only (no lists/`all`/commas), no area/device/label/`target` smuggling, `data.entity_id` and top-level/`data` conflicts rejected, only a plain `ha_call_service` can be tiered by its arguments (any other wrapped write tool or any delete proxy is T3), read proxies count as reads only when the wrapped tool is a read, `toggle` removed (unverifiable), HVAC mode whitelist, HA tools marked by `ha_`/`hass` name signature even on a renamed server.
- Approved payloads are re-validated at execution (range, targets); readback extended to climate temperature, HVAC mode, covers, media; entity-less T3 tools and non-stateful domains (scenes) no longer produce false failures.

**G-01 closure (approval integrity)** (`approval_store.py`, `proactive_tools.py`, `channel_bridge.py`, `serve.py`)
- Model cannot approve or execute: `record_decision`/`execute_pending_actions` blocked in `ToolExecutor`; `queue_action`/`check_permission`/`get_pending_actions` no longer offered to the channel agent; `homeassistant_*` action types cannot be authored by a model (`QueueActionTool`, `ProactiveAgent`).
- TTL ≤ 15 min (T3 = 10), single-use state machine, SHA-256 payload binding, requester binding, `approval_audit` trail.
- `yes all` approves T2 only, never T3 (bridge explains why). Approval phrases must be short, non-negated, non-question messages ("I do not approve <id>", "should I approve <id>?", "yes all the lights" are ignored). Parser errors fail closed.
- Pending approvals are reported honestly with id/expiry on the deterministic **and** the model-driven path.

**C — deterministic routing** (`smart_home/intents.py`, `agents/_ha_commands.py`)
- Parses on/off, "turn everything off", AC temperature, polite requests vs questions, negation, scheduling/conditions (explicitly refused), explicit entity ids, known household aliases, follow-ups ("turn it off" after a device was discussed), ambiguity → asks instead of guessing. Replies in the language of the latest message and report one of: verified / waiting for approval / denied / timeout / unavailable / mismatch / unverified.
- The legacy regex handler is no longer consulted (it lacked question/negation guards).

**D — utilities and timeouts** (`tools/current_datetime.py`, `agents/_utility_commands.py`)
- New `current_datetime` tool; `current_datetime` and `calculator` always available to the channel agent. Clock/date questions and pure arithmetic are answered without a model call for identified requests. Calculator hardened (huge powers, length, overflow).
- One wall-clock budget (60 s) per message across all model calls; timeouts produce a specific reply in the user's language instead of the generic fallback.

**E — explicit memory** (`server/explicit_memory.py`, delegated and reviewed)
- Store/correct/forget/recall only on explicit request, per requester, no model; ordinary chat is never stored; shared/empty requesters fail closed. Global-file memory writes (`memory_manage`, `user_profile_manage`) are blocked for channel users. Automatic extraction stays off.

**F — Telegram** (`channels/telegram.py`, `channel_bridge.py`, delegated)
- Auth before dedupe claim; bounded backoff; `retry_after` honoured; lossless message splitting; 5xx/transport retry; polite "text only" reply for non-text; per-stage structured diagnostics with correlation ids (`cid=tg-<update_id>`), tokens redacted incl. exception text; restart idempotency tested against real sqlite; failed notification → retry → sent exactly once tested.

## 3. Important architectural decisions
1. Enforcement lives in `ToolExecutor` (single choke point), not per agent; the model is never a security authority.
2. Allowlist now decides **T1 vs approval**, not allow vs reject: an unlisted light/switch needs human approval instead of being silently refused.
3. Parallel `orchestrator.py` work was **integrated, not discarded**: its verified-action/readback logic is kept and tested; new behaviour lives in two mixins (`_ha_commands.py`, `_utility_commands.py`) to avoid colliding with the parallel author. Its legacy regex methods remain in the file but are unreachable (cleanup candidate).
4. Deterministic utility shortcuts run only for identified requests (`JarvisSystem.ask`), so bare `agent.run()` and model-loop tests are unchanged.

## 4. Files changed
Modified: `agents/{_stubs,orchestrator,proactive_agent}.py`, `channels/telegram.py`, `cli/serve.py`, `security/capabilities.py`, `server/channel_bridge.py`, `smart_home/policy.py`, `system/orchestrator.py` (approval metadata in results), `tools/{__init__,_stubs,approval_store,calculator,memory_manage,proactive_tools,user_profile_manage}.py`, docs (`docs/local-jarvis.md`, `docs/delivery/JARVIS_CAPABILITIES.md`).
New: `agents/_ha_commands.py`, `agents/_utility_commands.py`, `server/explicit_memory.py`, `smart_home/intents.py`, `tools/current_datetime.py`.
New/updated tests: `tests/security/{test_ha_policy_enforcement,test_approval_self_approval}.py`, `tests/agents/{test_ha_commands,test_utility_commands,test_orchestrator}.py`, `tests/smart_home/{test_intents,test_smart_home}.py`, `tests/server/{test_explicit_memory,test_telegram_restart_recovery,test_channel_bridge}.py`, `tests/channels/{test_telegram_reliability,test_telegram}.py`, `tests/tools/*`.
Intentional test changes: bulk "yes all" no longer approves a high-tier action; Telegram 5xx is retried; model timeout now yields a specific message.
Files also edited by the **parallel author** (kept, not reverted): `orchestrator.py`, `channel_bridge.py`, `system/orchestrator.py`, `telegram.py` commands, `test_query_orchestrator.py`.

## 5. Security review and approval guarantees
An independent read-only review (14 findings) was run; high/medium findings were fixed and covered by tests: decoy-argument tiering (1), "all the lights" → house-wide off (2), negated/question approvals (3), legacy fallback (4), statements/conditions executing (5), proactive HA queueing (6), marking gaps (7), argument smuggling (8), false failures on approved execution (9), pending approvals hidden on the model path (10), utility hijack/overflow (16).

Guarantees (tested): the model cannot approve/execute/queue HA actions; forged approvals, wrong requester, replay, expiry, payload tampering and concurrent approval/execution all fail closed; tool/model output cannot approve; no executor route skips the policy; AC outside 18–28°C is rejected both before and after approval; T3 never approved in bulk.

## 6. Test commands and actual results
| Command | Result |
|---|---|
| `uv run pytest tests/smart_home tests/security tests/agents tests/server tests/channels tests/tools tests/cli tests/integration tests/test_query_orchestrator.py -q` | **5563 passed, 147 skipped** |
| per-directory run of every `tests/*` dir except `evals`, `bench`, `connectors` | **9559 passed**; 8 failures, all pre-existing external/live (below) |
| `uv run pytest tests/connectors -q` | 482 passed, 5 failed (live) |
| `uv run ruff check` on every changed `.py` | all checks passed |
Pre-existing/live failures (not caused by this work): `tests/engine/test_gemma_cpp.py::TestGemmaCppLive` ×4 (needs binary), `tests/skills/test_integration_live.py` ×4 (needs a running inference engine), `tests/connectors/test_new_connectors_live.py` ×4 (network/credentials), `tests/connectors/test_live_smoke.py::test_live_obsidian_full_pipeline` (fails identically at HEAD `f8fed2d6`: requester-identity hardening from an earlier commit). `tests/evals` and `tests/bench` were not run. Frontend untouched, so no frontend build.

## 7. Live verification and limitations
- **Verified live (read-only):** the real Home Assistant MCP server was reached through the new guard with the real tool objects: 11 HA tools discovered; `ha_search` and `ha_get_state` via the read proxy succeeded; a media-player write was held as T2, an AC write to 35°C was rejected, an unlock was held as T3 — none reached Home Assistant (approvals went to a temporary store). No live HA write was performed.
- **Telegram: LIVE VERIFIED after the authorized restart.** Service `openjarvis-local` restarted at `2026-12-19 09:57:47` as PID `461237`; `/health` returned `{"status":"ok"}`. Telegram read-only API checks returned `ok` for the bot and `private` for the allowed chat. Post-restart update receipts `503836317` and `503836318` appeared in `~/.openjarvis/sessions.db`. Each has a matching authorized user turn and assistant turn (`responded` / `verified`). No `reply_not_delivered` or `delivery_failed` warning was observed. The final Telegram client rendering was not captured.
- Telegram flaws only observable live: real long-poll 409 between two pollers, 4096-limit counting, crash mid-handling loses that one message rather than duplicating it, 5xx retry can duplicate a reply if the first request actually succeeded.

## 8. Remaining defects and risks
- Legacy `_try_home_assistant_action`/named/token/general-off methods in `orchestrator.py` are dead code (left to avoid editing the parallel author's file).
- `ApprovalStore.fail_execution` returns a failed approved action to PENDING; re-approving after a partially applied action could repeat the side effect.
- T1 includes AC `set_hvac_mode`/`set_fan_mode` on allowlisted climate entities (reversible).
- Approval prompt shows a truncated payload (the hash binds the full payload); `update_status` on the store has no state machine (no production callers).
- Without an API key, `rest:local` can request and approve its own REST approvals (the live config has a key).
- Alias/prior-context resolution is heuristic; the 4B model handles anything the parser does not recognise. Unrecognised memory phrasings ("keep in mind …") reach the model, which may claim it saved something.
- `explicit_memory.db` is plaintext (mode 600). `memory_store` is still in the live `agent.tools` list; consider removing it from `~/.openjarvis/config.toml` (not changed here).

## 9. Git state
Branch `fix/telegram-response-reliability`, HEAD `f8fed2d6`, 26 tracked files modified (+3494/−456) plus new untracked files above; no commit, push, stash change or reset. One pre-existing stash entry remains untouched.

## 10. Exact user action required
1. The restart is complete; no further restart authorization is required.
2. No live Telegram inbound action is currently pending: post-restart updates `503836317` and `503836318` were processed and paired with assistant replies.
3. Optional: approve cleanup of the dead legacy methods and the `memory_store` config change.
