# OpenJarvis - Overnight Audit and Integration Report

**Date:** 2026-12-21
**Branch:** `feature/reuse-first-capability-upgrade`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Source HEAD:** `2bfdc2077f6f319572cb0182a842b2bbbc52dd43`
**Merge base:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Configured model:** `qwen3.5:4b`
**Status:** **READY WITH DOCUMENTED LIMITATIONS**

## 1. Overall Status

The feature worktree is implementation-ready for authorized integration.
The known approval, requester-memory, Telegram/DeepResearch deadline,
Home Assistant, MCP, filesystem, notification, and source-documentation
issues found during the audit were fixed or verified. The work remains
uncommitted and undeployed, with live Telegram and live Home Assistant checks
explicitly not performed.

## Telegram Lifecycle Closeout

A later 120/300-second Telegram lifecycle pass added a persistent
`channel_request_jobs` row and reused the existing Telegram notification queue,
delivery ledger and crash-recovery machinery. It provides a 120-second initial
wait, a 300-second absolute deadline, progress/final delivery, `/cancel`,
restart interruption, replay fencing and terminal-row pruning. The
lifecycle-only suite passes `13` tests; the combined Telegram/ledger/recovery
suite passes `279` tests. The complete `tests/server` suite passes `1936`
tests with two isolated slow-local-discovery route-timing failures documented
as unrelated. No live Telegram or live HA action was performed.

## 2. Repository State

- Branch: `feature/reuse-first-capability-upgrade`
- HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Source HEAD: `2bfdc2077f6f319572cb0182a842b2bbbc52dd43`
- Merge base: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Tracked modified paths: `114`
- Untracked documentation paths: `8`
- Existing stash: `stash@{0}` preserved unchanged
- No staged changes
- No commit, push, merge, rebase, reset, stash modification, production
  deployment, service restart, live Telegram send, live HA write, or live HA
  discovery was performed

The diff is concentrated in prompt/context isolation, approval lifecycle,
Telegram/DeepResearch deadlines, managed-agent streaming, MCP/HA execution,
filesystem tools, and focused tests.

## 3. Completed Work

### Approval and authorization

- Bound exact-ID and bulk approval decisions to requester, chat/presentation
  context, persisted presentation, payload digest, and pending state.
- Added exact-payload deduplication and cross-store SQLite serialization.
- Added legacy payload-digest migration that backfills only legacy/empty
  digests and preserves non-empty mismatched digests.
- Enforced execution-lease age and payload/digest verification at settlement.
- Converted exception, replay, stale-lease, tampered-payload, and late-success
  settlements to conservative uncertain outcomes and persisted terminal state.
- Restricted generic approval actions to validated built-in/local action types.
- Derived approval descriptions and permission keys from the exact canonical
  payload instead of model-authored text.
- Canonicalized mutating action types before tier evaluation and forced
  mutating proposals to T2/T3 server-side policy.
- Preserved T2-only bulk approval behavior and T3 exclusion.

### Requester persona and memory

- Scoped the frozen prompt cache by authorization, requester, lane, owner,
  and shared namespace.
- Prevented static channel/managed requesters and scheduled lanes from
  implicitly loading private `MEMORY.md` or `USER.md`.
- Preserved explicit local-context behavior and explicitly shared household
  context handling.
- Added two-requester, household, scheduled-lane, and DeepResearch regressions.

### Telegram, DeepResearch, and notifications

- Preserved `120.0` seconds in ChannelBridge and JarvisSystem channel paths.
- Reconciled REST research, iMessage, and managed-agent defaults to 120 seconds.
- Capped managed-agent configuration at 120 seconds and combined nested
  outer deadlines with the earliest absolute expiry.
- Added remaining-budget propagation to engines and tool execution.
- Added bounded research-worker cancellation, joins, and post-deadline guards.
- Added notification in-progress claims and removed direct-send duplicate paths.
- Added hot API-key reload for served config keys and explicit revoked-key
  rejection; environment-key override remains process-restart-dependent.
- Verified persistent Telegram/notification state and deduplication paths with
  offline tests; no live send or poller test was performed.

### MCP, Home Assistant, and filesystem

- Added a process-wide bounded HA runner with separate worker naming.
- Added queued worker context/deadline checks so expired work is not invoked.
- Propagated taint and external-content fencing across successful and failed
  tool results.
- Added bounded parallel tool dispatch and copied taint Context into workers.
- Applied direct 300-second deadlines to direct generate/stream/stream_full
  routes.
- Preserved apply-patch no-final-newline markers and revalidated file
  size/mtime/ctime before overwriting concurrent edits.
- Bounded process-lifetime channel caches for notifications, history, and
  approval presentation/batch contexts.
- Replaced ordinary directory creation for supported platforms with dirfd and
  `O_NOFOLLOW` directory-chain creation.
- Retained a portable fallback for platforms without dirfd support.
- Preserved Home Assistant T2/T3 approval policy and read-only/write separation.

### Source integration and delivery documentation

- Source commit `2bfdc2077f6f319572cb0182a842b2bbbc52dd43` was reconciled.
- The source 75-second timeout change was intentionally excluded from runtime
  behavior because the feature requirement is 120 seconds.
- The source-only master/delivery documents were preserved and reconciled.
- Historical 75-second report and master summary now explicitly identify their
  source snapshot scope.
- Capability documentation continues to state the 120-second current behavior.

## 4. Security Review

| Area | Result |
|---|---|
| Exact/bulk approval binding | Closed |
| Approval replay/expiry/lease | Closed |
| Payload tampering/digest migration | Closed |
| Persona and memory isolation | Closed |
| T0-T3 enforcement | Preserved |
| Managed-agent 120-second bound | Closed |
| MCP/HA duplicate-name and policy boundaries | Preserved |
| Symlink and directory-race defenses | Closed |
| Queued-tool deadline enforcement | Closed |
| Notification silent-failure behavior | Reviewed; existing persistence/retry/unknown-send paths retained |
| Live HA writes | Not performed |

The final focused re-review returned no actionable findings.

## 5. Telegram and Timeout

- ChannelBridge: `_OLLAMA_REQUEST_TIMEOUT_SECONDS = 120.0`
- JarvisSystem: channel `timeout=120.0`
- REST research: shared `deadline_timeout=120.0`, `agent.run(timeout=120.0)`
- iMessage: shared `deadline_timeout=120.0`, `agent.run(timeout=120.0)`
- Managed-agent defaults: capped at `120.0`
- No runtime 75-second response override remains in channel/research/managed
  source paths.
- Live Telegram sends and live 120-second wall-clock behavior were not
  performed.

## 6. Test Evidence

| Verification | Result |
|---|---|
| Approval baseline | 144 passed |
| Generic approval/security suites | 267 passed |
| Memory baseline | 75 passed |
| Telegram/deadline baseline | 248 passed |
| Approval final/security suites | 240 passed |
| Approval lifecycle suites | 264 passed |
| Approval edge suites | 179 passed |
| Memory/persona/explicit-memory suite | 1058 passed |
| Channel 120-second suite | 120 passed |
| Research deadline/tool timeout suites | 61 passed |
| Managed-agent route/streaming suites | 105 passed |
| MCP/HA and filesystem suites | 117 passed; later edge rerun 73 passed |
| Broad relevant non-live suite | 4912 passed, 157 skipped |
| Final full non-live project suite | 12742 passed, 240 skipped, 776 warnings |
| Touched-file Ruff lint | Passed |
| Touched-file Ruff format | Passed |
| `compileall`/`py_compile` | Passed |
| `git diff --check` | Passed |
| pytest-asyncio fixture scope | Explicitly set to `function` in `pyproject.toml` |

Repository-wide Ruff lint remains affected by untouched/pre-existing
`src/openjarvis/mcp/israel_transport.py` findings. Repository-wide format
check also reports untouched/pre-existing formatting in files such as
`src/openjarvis/agents/_ha_commands.py`. These limitations were not changed
because they are outside the audit-owned scope.

## 7. Independent Review

Independent security and code reviews found and closed:

- Managed-agent timeout override
- Symlink-safe directory creation
- Static persona cache leakage
- Bulk exact-chat binding
- Prompt-cache isolation
- Late successful approval result reporting
- Exact-payload deduplication
- Legacy payload-digest migration
- Executing-lease/rejected settlement persistence
- Managed direct-run/setup retry deadlines
- Queued bounded-tool post-deadline execution

The final edge-case re-review returned no actionable findings.

## 8. Integration Package

### Exact tracked modified files

```text
docs/delivery/JARVIS_CAPABILITIES.md
docs/user-guide/mcp-external-servers.md
pyproject.toml
src/openjarvis/agents/_ha_commands.py
src/openjarvis/agents/_stubs.py
src/openjarvis/agents/deep_research.py
src/openjarvis/agents/executor.py
src/openjarvis/agents/monitor_operative.py
src/openjarvis/agents/operative.py
src/openjarvis/agents/orchestrator.py
src/openjarvis/agents/proactive_agent.py
src/openjarvis/agents/research_loop.py
src/openjarvis/agents/scheduler.py
src/openjarvis/agents/simple.py
src/openjarvis/channels/imessage_daemon.py
src/openjarvis/cli/ask.py
src/openjarvis/cli/auth_cmd.py
src/openjarvis/cli/chat_cmd.py
src/openjarvis/cli/memory_cmd.py
src/openjarvis/cli/serve.py
src/openjarvis/core/types.py
src/openjarvis/engine/_async_loop.py
src/openjarvis/engine/_openai_compat.py
src/openjarvis/engine/apple_fm.py
src/openjarvis/engine/nim.py
src/openjarvis/mcp/client.py
src/openjarvis/mcp/loader.py
src/openjarvis/prompt/builder.py
src/openjarvis/scheduler/scheduler.py
src/openjarvis/sdk.py
src/openjarvis/security/file_policy.py
src/openjarvis/server/agent_manager_routes.py
src/openjarvis/server/api_routes.py
src/openjarvis/server/app.py
src/openjarvis/server/auth_middleware.py
src/openjarvis/server/channel_bridge.py
src/openjarvis/server/explicit_memory.py
src/openjarvis/server/research_router.py
src/openjarvis/server/routes.py
src/openjarvis/server/session_store.py
src/openjarvis/smart_home/policy.py
src/openjarvis/system/builder.py
src/openjarvis/system/core.py
src/openjarvis/system/orchestrator.py
src/openjarvis/tools/_stubs.py
src/openjarvis/tools/apply_patch.py
src/openjarvis/tools/approval_execution.py
src/openjarvis/tools/approval_store.py
src/openjarvis/tools/file_write.py
src/openjarvis/tools/knowledge_tools.py
src/openjarvis/tools/memory_manage.py
src/openjarvis/tools/proactive_tools.py
src/openjarvis/tools/request_context.py
src/openjarvis/tools/shell_exec.py
src/openjarvis/tools/storage/ingest.py
src/openjarvis/tools/storage_tools.py
src/openjarvis/tools/user_profile_manage.py
tests/agents/test_continuation.py
tests/agents/test_deep_research.py
tests/agents/test_monitor_operative.py
tests/agents/test_orchestrator.py
tests/agents/test_proactive_agent.py
tests/agents/test_research_loop.py
tests/agents/test_simple.py
tests/agents/test_system_prompt_builder_integration.py
tests/channels/test_imessage_daemon.py
tests/cli/test_config_utf8.py
tests/cli/test_memory_cmd.py
tests/cli/test_serve_channel_wiring.py
tests/cli/test_serve_tools.py
tests/engine/test_apple_fm_engine.py
tests/engine/test_nim.py
tests/engine/test_openai_compat.py
tests/integration/test_integration.py
tests/mcp/test_client.py
tests/mcp/test_discovery.py
tests/mcp/test_loader.py
tests/memory/test_ingest.py
tests/operators/test_operators.py
tests/prompt/test_builder.py
tests/prompt/test_persona_scope.py
tests/prompt/test_system_prompt_builder_few_shot.py
tests/scheduler/test_scheduler.py
tests/sdk/test_sdk.py
tests/security/test_approval_execution_states.py
tests/security/test_approval_self_approval.py
tests/security/test_approval_text_parsing.py
tests/security/test_ha_policy_enforcement.py
tests/security/test_taint_propagation.py
tests/server/test_agent_manager_routes.py
tests/server/test_api_routes.py
tests/server/test_approval_routes.py
tests/server/test_auth_middleware.py
tests/server/test_channel_bridge.py
tests/server/test_channel_bridge_deep_research.py
tests/server/test_deep_research_tools_wiring.py
tests/server/test_delivery_ledger.py
tests/server/test_explicit_memory.py
tests/server/test_managed_agent_resolved_tools.py
tests/server/test_managed_agent_streaming.py
tests/server/test_routes.py
tests/smart_home/test_smart_home.py
tests/test_query_orchestrator.py
tests/tools/test_apply_patch.py
tests/tools/test_file_write.py
tests/tools/test_knowledge_graph.py
tests/tools/test_memory_manage.py
tests/tools/test_proactive_tools.py
tests/tools/test_shell_exec.py
tests/tools/test_storage_tools.py
tests/tools/test_stubs.py
tests/tools/test_text_file_tools_utf8.py
tests/tools/test_tool_timeout.py
tests/tools/test_user_profile_manage.py
```

### Exact untracked files

- `OPENJARVIS_MASTER_PROJECT_SUMMARY.md`
- `docs/delivery/10_OPENJARVIS_OVERNIGHT_AUDIT_REPORT.md`
- `docs/delivery/5_FINAL_DEPLOYMENT_LIVE_VERIFICATION_REPORT.md`
- `docs/delivery/6_FINAL_PRODUCTION_LIVE_ACCEPTANCE_REPORT.md`
- `docs/delivery/7_FINAL_PRODUCTION_GAP_AUDIT.md`
- `docs/delivery/8_FINAL_ACCEPTANCE_GAP_AUDIT.md`
- `docs/delivery/9_BOT_RESPONSE_TIMEOUT_75_REPORT.md`
- `docs/delivery/OPENJARVIS_PUBLIC_PROJECT_INTEGRATION_PLAN.md`

### Proposed commit scope

1. Implementation commit: `src/openjarvis/**`, `pyproject.toml`, and directly
   related `tests/**` changes.
2. Documentation commit: `docs/delivery/JARVIS_CAPABILITIES.md`,
   `docs/user-guide/mcp-external-servers.md`, `10_OPENJARVIS_OVERNIGHT_AUDIT_REPORT.md`,
   and `OPENJARVIS_PUBLIC_PROJECT_INTEGRATION_PLAN.md`.

Files not recommended for the implementation commit:

- `OPENJARVIS_MASTER_PROJECT_SUMMARY.md`
- `docs/delivery/5_FINAL_DEPLOYMENT_LIVE_VERIFICATION_REPORT.md`
- `docs/delivery/6_FINAL_PRODUCTION_LIVE_ACCEPTANCE_REPORT.md`
- `docs/delivery/7_FINAL_PRODUCTION_GAP_AUDIT.md`
- `docs/delivery/8_FINAL_ACCEPTANCE_GAP_AUDIT.md`
- `docs/delivery/9_BOT_RESPONSE_TIMEOUT_75_REPORT.md`

These are historical source snapshots and should be included only through a
separate archival documentation decision.

## 9. Pending Authorization

- Commit the feature-branch worktree
- Push or merge to the source/base branch
- Deploy or restart `openjarvis-local.service`
- Send a live Telegram message or test live Telegram recovery
- Perform live HA discovery or live HA write
- Perform live 120-second wall-clock verification
- Change the configured model or production configuration

## 10. Next Actions

1. Obtain separate authorization for commit/integration.
2. Review and commit the worktree only after authorization.
3. Obtain a separate deployment/restart authorization.
4. Run live Telegram 120-second and delivery recovery checks.
5. Run live Home Assistant read-only discovery first, then T2/T3 approval
   checks only if HA writes are explicitly authorized.
