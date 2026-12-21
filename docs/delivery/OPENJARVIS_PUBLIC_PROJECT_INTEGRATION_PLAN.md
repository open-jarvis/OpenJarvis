# OpenJarvis Public Project Integration Plan

**Date:** 2026-12-19
**Branch:** `feature/reuse-first-capability-upgrade`
**Production/development source branch:** `fix/telegram-response-reliability`
**Baseline commit:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Current research HEAD:** `2bfdc2077f6f319572cb0182a842b2bbbc52dd43`
**Configured model:** `qwen3.5:4b`
**Inference:** Ollama
**Production service:** `openjarvis-local.service`
**Status:** **READY WITH DOCUMENTED LIMITATIONS — AUTHORIZED INTEGRATION / COMMIT / DEPLOYMENT REMAIN PENDING**
**Feature branch:** `feature/reuse-first-capability-upgrade`
**Feature starting/final HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602` (changes remain uncommitted)
**Production-code baseline:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Development fix branch HEAD:** `2bfdc2077f6f319572cb0182a842b2bbbc52dd43` (unchanged)
**Verdict:** `READY WITH DOCUMENTED LIMITATIONS`

**2026-12-21 reconciliation update:** the exact-ID bulk approval
presentation-chat gap and reusable-builder persona-cache leak are closed in
the worktree with focused regression coverage. The source branch's 75-second
timeout commit is intentionally not preserved as the current behavior:
channel, REST research, iMessage and managed-agent defaults are reconciled to
the required 120-second budget, with shared execution deadlines. Source-only
75-second delivery documents remain as historical source snapshots and are
explicitly labeled. No commit, push, merge, deployment, restart, Telegram send
or Home Assistant write is authorized.

**2026-12-21 final-review update:** independent review identified four
integration findings in generic managed-agent deadline propagation, late
approval-execution uncertainty, exact-payload approval deduplication, and
legacy payload-digest migration. Those fixes and the subsequent edge cases
identified in the focused re-review are now implemented; the final re-review
returned no actionable findings.

**2026-12-21 closeout update:** the four findings and the subsequent
deadline/lease/dedup edge cases are implemented. The final re-review returned
no actionable findings. The post-format full non-live project suite passed
`12742` tests with `240` skipped.

**2026-12-21 Telegram lifecycle update:** Telegram now has a durable
120-second initial-response window and a 300-second absolute request deadline.
Progress/final notifications, `/cancel`, restart interruption, update
deduplication, notification replay fences, terminal-job pruning and close
shutdown ordering are implemented and offline-verified. The focused
Telegram/ledger/recovery suite passes `279` tests, and the lifecycle-only
suite passes `13` tests. The complete `tests/server` suite passes `1936`
tests; two unrelated slow-local-discovery route-timing parameterizations
remain failing in isolation and no live Telegram or live HA action is authorized.

**2026-12-21 final Telegram reliability audit:** the actual worktree remains
unchanged at the baseline HEAD with one stash and no staged changes. The audit
closed early receipt, ambiguous-send, worker timeout, late-result, textless
update and orderly-shutdown findings. Final focused verification passes `447`
tests; lifecycle-only passes `19`; full `tests/server` passes `1942` with the
two unrelated slow-local-discovery timing parameterizations still failing.
Executive status is **READY WITH LIMITATIONS** for separately authorized
controlled live verification. No live Telegram, live HA, deployment, restart,
commit or push is authorized.

**2026-12-21 worker lifecycle audit:** Telegram, tool, HA and Research
workers are bounded. Telegram permits 4 live workers and 8 queued submissions;
the tool runner permits 8 live/8 pending; HA permits 4 live/8 pending. Search
and clarification workers reuse the bounded tool runner instead of creating
fresh daemon threads. Shutdown is bounded and running threads are not forcibly
terminated. The combined worker/Telegram/MCP/HA suite passes `626` tests;
the full `tests/server` suite passes `1945` with the two known unrelated
Local Discovery timing failures. Executive status remains **READY WITH
LIMITATIONS** until live verification under separate approval.

## Quick Summary

- Branch: `feature/reuse-first-capability-upgrade`
- Worktree implementation: MCP provenance/collision handling, read-only discovery, shared
  execution deadlines, interactive/scheduled lane isolation, Hebrew/English HA
  follow-ups, shared/synthetic memory isolation, explicit-memory action grants,
  memory-index workspace/symlink boundaries and the 120-second bot/Ollama budget.
- Verification: final changed-file Ruff passed; complete server suite passed
  `1873`; final changed-area non-live suite passed `5943` with `193` skipped and
  `4` live tests deselected; focused final suite passed `1106`.
- Independent terminal security review: no P0/P1 findings; the 2026-12-21
  reconciliation closed the exact-ID/bulk presentation and persona-cache findings.
- Independent terminal code review: no remaining P0/P1 correctness issues.
- Remaining authorization blockers: commit/merge/deploy/restart/live-send/live-write
  actions remain unauthorized. Source 75-second behavior is retained only as
  historical documentation, not as current feature behavior.
- No commit, push, merge, production deployment, restart, Telegram live send,
  or live Home Assistant write was performed.
- Production baseline: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Existing stash: preserved unchanged.

## 1. Executive Verdict

OpenJarvis already contains most of the capabilities required for this mission:

- one Telegram poller and one `ChannelBridge`;
- private-chat sender/chat allowlists;
- durable update receipts and delivery ledgers;
- explicit, requester-isolated memory;
- server-authoritative T0/T1/T2/T3 Home Assistant policy;
- human-only T2/T3 approval enforcement;
- bounded retries and ambiguous delivery states;
- bounded notification queues with deduplication;
- one Ollama inference path using `qwen3.5:4b`;
- existing Skills, subagent, MCP, retrieval, scheduler and notification components.

The best public-project ideas do **not** justify replacing or wrapping OpenJarvis in another runtime.

The recommended integration direction is:

1. keep OpenJarvis as the sole chat, orchestration, authorization and approval authority;
2. harden MCP catalog uniqueness and tool provenance;
3. add or test explicit separation between interactive Telegram turns and scheduled work;
4. improve server-side contextual clarification and route observability;
5. do not adopt MIRA's automatic memory extraction or AGPL implementation;
6. keep the existing explicit-memory and retrieval backends;
7. start Home Assistant discovery with the built-in `/api/mcp` endpoint and read-only tools;
8. evaluate HA-MCP 9.5.0 as a source of features only, not as another runtime;
9. keep no voice implementation and keep HanLP disabled;
10. do not deploy or restart anything at this checkpoint.

The implementation below was completed only on the feature branch. No
production configuration, database, service, Telegram poller or live
Home Assistant state was changed.

## 1A. Feature Branch Implementation Status

| Improvement | Status | Implementation | Verification |
|---|---|---|---|
| MCP provenance and collisions | **Implemented and tested** | MCP tools are tagged with source/server metadata. Cross-server names keep the first discovery; built-in tools win over MCP names; the resolved catalog is recorded for diagnostics. | MCP loader/discovery and ToolExecutor collision tests |
| Read-only MCP/HA mode | **Implemented and tested** | Server config supports `read_only: true`; loader, system-builder and managed-agent discovery apply the central HA policy and import only read-classified HA tools. | 316 focused tests and broader 2109-test suite |
| Scheduled/interactive lane isolation | **Implemented and tested** | Request context now carries `interactive` or `scheduled` lane metadata. Task and managed-agent schedulers set the scheduled lane; Telegram ChannelBridge sets the interactive lane. | Scheduler lane and ToolExecutor propagation tests |
| Hebrew/English HA follow-ups | **Implemented and tested** | Shared policy resolves prior entity/room/domain context, handles mixed-language pronouns and returns clarification for ambiguous mixed-domain history instead of guessing. | Hebrew, English, unique and ambiguous follow-up tests |
| 120-second bot timeout | **Implemented on feature branch** | Channel and Ollama channel-agent paths use a 120-second response budget. No service reload/restart was performed. | Existing timeout test updated for 120 seconds |
| Shared DeepResearch/tool deadline | **Implemented and tested** | Request context stores one earliest wall-clock deadline; model generation, direct HA reads, orchestrator/operative/monitor loops and nested ToolExecutor calls use remaining time. Mutations and tool execution stop at the deadline. | DeepResearch, ToolExecutor, ChannelBridge and system-orchestrator deadline tests |
| Shared/synthetic memory isolation | **Implemented and tested** | REST memory namespace derivation rejects all shared household, bearer-key and synthetic principals before indexing or persistence. | REST memory route and shared/synthetic principal tests |
| Operation-specific explicit memory | **Implemented and tested** | Store/correct/forget/list/recall are distinguished server-side. Persistent memory, persona, knowledge graph and model-callable storage writes require the matching operation marker; implicit operative/monitor state persistence is disabled. | Explicit-memory parser, memory/persona/file, knowledge graph and operative/monitor tests |
| Memory-index filesystem boundary | **Implemented and tested** | SDK, CLI, REST and MCP index paths resolve workspace roots, reject sensitive targets and skip/reject resolved symlink targets outside the workspace. | SDK, CLI, REST, MCP and ingest workspace/sensitive/symlink tests |

### Files changed

Implementation files:

- [mcp/loader.py](../../src/openjarvis/mcp/loader.py)
- [mcp/external discovery in system/builder.py](../../src/openjarvis/system/builder.py)
- [managed-agent MCP discovery](../../src/openjarvis/server/agent_manager_routes.py)
- [ToolExecutor](../../src/openjarvis/tools/_stubs.py)
- [request context](../../src/openjarvis/tools/request_context.py)
- [ToolCall identity](../../src/openjarvis/core/types.py)
- [task scheduler](../../src/openjarvis/scheduler/scheduler.py)
- [managed-agent scheduler](../../src/openjarvis/agents/scheduler.py)
- [ChannelBridge](../../src/openjarvis/server/channel_bridge.py)
- [Home Assistant policy](../../src/openjarvis/smart_home/policy.py)
- [agent orchestrator](../../src/openjarvis/agents/orchestrator.py)
- [system orchestrator](../../src/openjarvis/system/orchestrator.py)
- [JarvisSystem Telegram timeout paths](../../src/openjarvis/system/core.py)

Documentation and regression tests were updated in-place where existing
coverage already existed:

- [JARVIS_CAPABILITIES.md](JARVIS_CAPABILITIES.md)
- [MCP external-server guide](../user-guide/mcp-external-servers.md)
- [MCP loader tests](../../tests/mcp/test_loader.py)
- [MCP discovery tests](../../tests/mcp/test_discovery.py)
- [ToolExecutor tests](../../tests/tools/test_stubs.py)
- [scheduler tests](../../tests/scheduler/test_scheduler.py)
- [smart-home follow-up tests](../../tests/smart_home/test_smart_home.py)
- [channel timeout tests](../../tests/server/test_channel_bridge.py)

## Independent Review Findings

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | [policy.py](../../src/openjarvis/smart_home/policy.py) | 759-768, 1153-1163 | Read classification was checked before mutating/sensitive patterns, allowing mixed read/write names to be treated as read-only. Exact service classification and read-payload validation were incomplete. Fixed by prioritizing sensitive/normal patterns, exact proxy names and nested read validation. | 9/10 |
| 2 | 🟡 MEDIUM | [deep_research.py](../../src/openjarvis/agents/deep_research.py), [channel_bridge.py](../../src/openjarvis/server/channel_bridge.py) | 218-290, 344-518, 529-540, 2855-2858 | DeepResearch ignored an overall channel deadline and could continue generation/tool calls beyond the Telegram response budget. Fixed by adding one shared deadline, remaining-time generation arguments, deadline checks and timeout reporting. | 9/10 |

### Terminal independent verification

- Independent security review: **no P0/P1 findings**; final merge audit found
  two reproducible P2 findings.
- Independent code review: **no remaining P0/P1 correctness issues found**,
  confidence `99%`.
- Additional final fixes verified in this pass:
  shared earliest-deadline propagation across model generation and direct/nested
  tool execution; REST/shared/synthetic memory isolation; operation-specific
  store/correct/forget memory authorization; implicit operative/monitor state
  persistence disabled; knowledge graph scheduled-lane rejection; and SDK/CLI,
  REST and MCP memory-index workspace/sensitive/symlink boundaries.

## Final Merge Readiness Audit — 2026-12-20

### Actual Git state

- Current branch: `feature/reuse-first-capability-upgrade`
- Current/feature HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Source HEAD: `2bfdc2077f6f319572cb0182a842b2bbbc52dd43`
- Merge base: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- Source-only commits: `2bfdc207` (`fix(channels): increase Telegram timeout to 75 seconds`);
  feature worktree overrides the channel-facing budget to 120 seconds.
- Feature-only commits relative to source: none
- Commit graph key: `2bfdc207` is a direct child of the baseline and source
  tip; `b2fc53cd` remains the feature HEAD and merge base. No feature commit
  is present after the baseline.
- Feature branch is not committed ahead of the baseline and no staged changes exist.
- Working tree: 114 tracked modified files and 8 untracked project/doc paths.
- No staged changes.
- Full working diff against the feature baseline: 114 tracked files changed,
  with no tracked additions or renames identified in the current audit.
- Existing stash: `stash@{0} 51bd23496a5f6683bd16545f77728c1fa7ae4d27` with subject
  `On fix/telegram-response-reliability: Local changes from pull request #1540 after fork trust was revoked`;
  stash integrity check resolved its commit object and unchanged hash.

### Source-branch integration verification

- Source commit `2bfdc207` adds six delivery-document files, updates
  `JARVIS_CAPABILITIES.md`, and changes Telegram/Ollama timeout code and one test.
- The feature worktree overrides the channel-facing budget to 120 seconds:
  `_OLLAMA_REQUEST_TIMEOUT_SECONDS = 120.0` in ChannelBridge and `timeout=120.0`
  in JarvisSystem.
- `system/core.py` and `tests/server/test_channel_bridge.py` are byte-identical
  to the source commit versions.
- `channel_bridge.py` differs from source because the worktree contains additional
  deadline/lane fixes beyond the source timeout commit.
- The six source-added master/delivery documents are present in the feature
  worktree and reconciled as historical source records where they contain the
  obsolete 75-second value.

### Merge blockers found

| # | Severity | File | Lines | Finding | Confidence |
|---|----------|------|-------|---------|------------|
| 1 | P2 (closed) | [proactive_tools.py](../../src/openjarvis/tools/proactive_tools.py), [approval_store.py](../../src/openjarvis/tools/approval_store.py) | Bulk and exact-ID presentation-chat binding | Bulk missing/mismatched chat is rejected before state change; exact-ID safeguards remain intact. Focused approval suites pass `147`. | 10/10 |
| 2 | P2 (closed) | [builder.py](../../src/openjarvis/prompt/builder.py) | Reused-builder persona cache could retain private content across requester/lane scopes | Frozen prompt cache now includes authorization/requester/owner/lane/shared-namespace scope; channel and scheduled private persona remains denied. | 9/10 |
| 3 | P1 | Feature/source Git state | — | Feature branch HEAD is baseline `b2fc53c`, source has one commit ahead, and the feature implementation exists only as uncommitted worktree changes. Source-only delivery documents are absent. Safe merge review requires source integration and an authorized commit first. | 10/10 |

The bulk `yes all` path is already chat-bound and its cross-chat rejection test passes.
The exact-ID finding is separate and reproducible.

### Direct merge-audit validation

- 20 targeted selectors passed: 120-second timeout, MCP duplicate precedence/read-only
  discovery, built-in precedence, lane propagation, nested deadlines, HA mixed
  payload rejection, T3 memory, memory-index sensitive/symlink boundaries,
  cross-chat bulk approval and wrong-requester approval.
- Direct isolated exact-ID probe: mismatched chat/presentation context approved
  the exact action; reproduced.
- Serve persona suite: 4 passed.
- Cross-chat/other-requester approval suite: 2 passed.
- Channel persona-builder test: 1 passed.
- Exact targeted merge-audit command:
  16 selector nodes covering channel timeout, MCP precedence/read-only filtering,
  lane propagation, nested deadlines, HA mixed payload/T3 policy, memory-index
  sensitive/symlink boundaries, bulk cross-chat approval and wrong-requester approval;
  result: `20 passed`.
- Inherited evidence from this review session: complete server suite
  `1873 passed`; changed-area non-live suite `5943 passed, 193 skipped`;
  operation-specific memory suite `1106 passed`.

### Architecture and safety state

- Live `openjarvis-local.service`: inactive, `MainPID=0`; live behavior remains
  NOT VERIFIED.
- Main serve path creates one `ChannelBridge`; app/managed fallback paths reuse
  the existing bridge or create one only when no bridge exists.
- One Telegram `start_polling()` call is visible in the source tree.
- `qwen3.5:4b` and Ollama are unchanged in the implementation diff.
- No tracked config, database, secret, credential or production file is changed.
- No tracked file was added or renamed; the only untracked item is the
  integration-plan Markdown report.
- Ignored repository groups include `.venv/`, `frontend/`, `rust/`, test/build
  caches and package artifacts; no repo-local `.env`, `.db`, `.sqlite`, secret,
  credential or production-config file was identified as a relevant change.
- No commit, push, merge, rebase, reset, clean, stash modification,
  deployment, restart or live write was performed.

### Remaining blockers

1. Bind exact action-ID approvals to the presented chat/requester context.
2. Scope channel/managed persona memory or exclude global MEMORY/USER content.
3. Integrate source commit `2bfdc207` and its documentation accurately.
4. Commit the feature worktree only after explicit authorization.
5. Complete live Telegram, HA, Ollama and production-process verification separately.


## 2. Environment and Git Safety Verification

### Repository state

- origin: `https://github.com/dorondayan/OpenJarvis.git`
- upstream: `https://github.com/open-jarvis/OpenJarvis.git`
- origin and upstream repository access: verified.
- research branch at initial verification: `fix/telegram-response-reliability`
- feature branch: `feature/reuse-first-capability-upgrade`
- feature HEAD: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- current fix-branch HEAD: `2bfdc2077f6f319572cb0182a842b2bbbc52dd43`
- baseline `b2fc53cd62426b518ea62bd5efb9c43fe1718602` is an ancestor of current HEAD.
- merge base for feature and source branches is `b2fc53cd62426b518ea62bd5efb9c43fe1718602`;
- the relevant source-branch code change is the 75-second channel/Ollama timeout;
  the feature worktree overrides the channel-facing value to 120 seconds;
- no source-branch code change remains missing from the relevant review areas.
- current HEAD is the source 75-second Telegram timeout commit; the feature worktree
  now carries the required 120-second bot override.
- at the start of research, the worktree was clean except for no tracked modifications;
- implementation changes are isolated to the feature branch and no existing
  tracked/untracked file was overwritten;
- the integration plan remains the only new untracked deliverable.
- stash: exactly one existing stash remains:
  `stash@{0} 51bd2349 On fix/telegram-response-reliability: Local changes from pull request #1540 after fork trust was revoked`
- no reset, clean, stash, rebase, merge, commit or push was performed.

### Host and service state

The actual environment reports Ubuntu 26.04.1 LTS, hostname `HA`, matching the documented production-host identity. It has no container marker and no SSH alias configuration.

Current live service state is **NOT the same as the earlier delivery reports**:

- `openjarvis-local.service` is currently `inactive`;
- systemd reports `MainPID=0`;
- no external SSH production connection was configured or attempted;
- no live Telegram or Home Assistant check was performed.

Accordingly:

- production status is `NOT VERIFIED`;
- the earlier reports are evidence of earlier work, not proof of the current service state;
- no production process, database or configuration was read or changed;
- the 120-second channel timeout override is not treated as deployed;
- the existing one-bot/one-poller constraint was not disturbed.

## 3. Baseline and Existing Architecture

The primary evidence sources were:

- [OPENJARVIS_MASTER_PROJECT_SUMMARY.md](../../OPENJARVIS_MASTER_PROJECT_SUMMARY.md)
- [CONSOLIDATED_STATUS_2026-12-19.md](CONSOLIDATED_STATUS_2026-12-19.md)
- [MASTER_MISSION_COMPLETION_REPORT.md](MASTER_MISSION_COMPLETION_REPORT.md)
- [FINAL_NATURAL_LANGUAGE_ACCEPTANCE_REPORT.md](FINAL_NATURAL_LANGUAGE_ACCEPTANCE_REPORT.md)
- [TELEGRAM_LIVE_DIAGNOSTICS_SUMMARY.md](TELEGRAM_LIVE_DIAGNOSTICS_SUMMARY.md)
- [P0_APPROVAL_SECURITY_REPORT.md](P0_APPROVAL_SECURITY_REPORT.md)
- [3_SECURITY_REVIEW_SUMMARY.md](3_SECURITY_REVIEW_SUMMARY.md)
- [9_BOT_RESPONSE_TIMEOUT_75_REPORT.md](9_BOT_RESPONSE_TIMEOUT_75_REPORT.md)
- [HA_ACTION_COMMAND_STATUS.md](HA_ACTION_COMMAND_STATUS.md)
- [7_FINAL_PRODUCTION_GAP_AUDIT.md](7_FINAL_PRODUCTION_GAP_AUDIT.md)

### Existing component ownership

| Area | Primary OpenJarvis implementation | Existing test evidence |
|---|---|---|
| Telegram polling and sends | [telegram.py](../../src/openjarvis/channels/telegram.py) | reliability, delivery semantics, conflict, crash/restart tests |
| Channel routing and response formation | [channel_bridge.py](../../src/openjarvis/server/channel_bridge.py) | channel bridge and approval tests |
| Conversation/session persistence | [session_store.py](../../src/openjarvis/server/session_store.py) | session-store, delivery-ledger and restart tests |
| Explicit memory | [explicit_memory.py](../../src/openjarvis/server/explicit_memory.py) | 132 test functions in `tests/server/test_explicit_memory.py` |
| Agent orchestration | [orchestrator.py](../../src/openjarvis/agents/orchestrator.py), [core.py](../../src/openjarvis/system/core.py) | agent/orchestrator suites |
| Skills | [src/openjarvis/skills](../../src/openjarvis/skills/) | loader, parser, translator, security and integration tests |
| MCP discovery/adapters | [loader.py](../../src/openjarvis/mcp/loader.py), [mcp_adapter.py](../../src/openjarvis/tools/mcp_adapter.py) | loader, cache and adapter tests |
| Home Assistant policy | [policy.py](../../src/openjarvis/smart_home/policy.py) | 28 policy tests plus HA/approval suites |
| Human approvals | [approval_store.py](../../src/openjarvis/tools/approval_store.py), [approval_execution.py](../../src/openjarvis/tools/approval_execution.py) | 10 self-approval tests plus execution-state and text tests |
| Scheduled tasks | [agents/scheduler.py](../../src/openjarvis/agents/scheduler.py), [scheduler.py](../../src/openjarvis/scheduler/scheduler.py), [store.py](../../src/openjarvis/scheduler/store.py) | scheduler store/task suite |
| Notifications | [channel_bridge.py](../../src/openjarvis/server/channel_bridge.py), [session_store.py](../../src/openjarvis/server/session_store.py) | persistence, dedupe, retry and recovery tests |
| Legacy automatic fact memory | [memory/service.py](../../src/openjarvis/memory/service.py), [memory/extractor.py](../../src/openjarvis/memory/extractor.py), [memory/store.py](../../src/openjarvis/memory/store.py) | memory/fact-extractor suites |

### Existing test evidence

The delivery reports document separate, overlapping suites rather than additive populations. Reuse only the evidence and caveats below:

- broad non-live suite: `11856 passed, 233 skipped, 20 deselected`;
- broad security/HA/tools/agents/CLI/server/channel/session suite: `7222 passed, 139 skipped`;
- server/channel/session suite: `2909 passed, 2 skipped`;
- Telegram suite: `428 passed`;
- natural-language/HA/Telegram final relevant suite: `372 passed`;
- 120-second timeout focused suite: `114 passed`;
- frontend suite: `166 passed` only where frontend changes were in scope;
- direct and broad live checks remain limited by credentials and test windows.

Feature-branch verification completed on 2026-12-19:

- final Ruff check: **passed** on every changed Python implementation/test file;
- focused post-fix suite: **263 passed**;
- ToolExecutor/identity/REST memory focused suite: **99 passed**;
- final memory/deadline/file/HA suite: **346 passed**;
- operation-specific memory/agent/KG suite: **1106 passed**;
- SDK/CLI/memory ingest suite: **137 passed**;
- complete server suite: **1873 passed**;
- changed-area non-live suite:
  **5943 passed, 193 skipped, 4 live tests deselected**;
- terminal independent security review: **no P0/P1 findings**; final merge
  audit found two P2 security/isolation findings;
- terminal independent code review: **no remaining P0/P1 correctness issues**;
- exact final validation commands:
  - `.venv/bin/pytest -q tests/server` — **1873 passed**;
  - `.venv/bin/pytest -q -m 'not live' tests/agents tests/operators tests/tools tests/memory tests/smart_home tests/security tests/mcp tests/engine tests/scheduler tests/channels tests/sdk tests/cli/test_memory_cmd.py tests/test_query_orchestrator.py tests/integration/test_integration.py` — **5943 passed, 193 skipped, 4 deselected**;
  - `.venv/bin/pytest -q tests/tools/test_memory_manage.py tests/tools/test_user_profile_manage.py tests/tools/test_text_file_tools_utf8.py tests/tools/test_storage_tools.py tests/tools/test_knowledge_graph.py tests/agents/test_monitor_operative.py tests/operators/test_operators.py tests/server/test_explicit_memory.py tests/server/test_managed_agent_resolved_tools.py` — **1106 passed**;
  - final changed-file Ruff checks — **passed**;
  - final `compileall` checks — **passed**.
- a full-suite attempt before final fixes reported
  **12586 passed, 249 skipped** but included live/environment failures and one
  requester-context unit failure; the unit failure was fixed and the final
  complete server and changed-area non-live suites pass.
- no live Telegram send, live HA write, live MCP discovery or service restart
  was performed.

No upstream public-project test suite was executed from untrusted source code. Upstream CI/test evidence is source evidence only, and upstream test pass rates are **NOT VERIFIED** here.

## 4. Public Project Research

## 4.1 OpenClaw

**Official repository:** [openclaw/openclaw](https://github.com/openclaw/openclaw)  
**Verified HEAD:** `a98b3cacf378a1cf20269d36e65c19174d88ed66`  
**Default branch:** `main`  
**Package version:** `2026.12.15`  
**License:** MIT  
**Maintenance:** active; latest inspected commit was pushed on 2026-12-19.

### Verified implementation areas

- Telegram plugin:
  [extensions/telegram/src/channel.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/extensions/telegram/src/channel.ts)
- Telegram monitor and polling:
  [extensions/telegram/src/monitor.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/extensions/telegram/src/monitor.ts)
- Gateway channel lifecycle:
  [src/gateway/server-channels.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/gateway/server-channels.ts)
- Cron implementation:
  [src/cron/service.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/cron/service.ts),
  [src/cron/store.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/cron/store.ts)
- Memory plugin:
  [extensions/memory-core/index.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/extensions/memory-core/index.ts)
- Plugin loader:
  [src/plugins/loader.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/plugins/loader.ts)
- Direct-DM guard:
  [src/channels/direct-dm-guard-policy.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/channels/direct-dm-guard-policy.ts)
- Sender allowlists:
  [src/channels/allow-from.ts](https://github.com/openclaw/openclaw/blob/a98b3cacf378a1cf20269d36e65c19174d88ed66/src/channels/allow-from.ts)

### Telegram and conversation lifecycle

The source implements polling/monitoring with a polling lease, persisted update offsets, bot identity detection, DM/group policies, topic/thread routing, session targets and outbound delivery adapters. Unknown DMs use pairing rather than open access.

OpenJarvis is already stronger in its specific Telegram reliability ledger and human-approval semantics. OpenClaw's polling lease and persisted offsets are useful patterns but do not justify a second poller or gateway.

### Agent orchestration, Skills and plugins

OpenClaw has one Gateway control plane, plugin SDKs, channel contracts, Skills, subagent-oriented tooling and MCP test/e2e lanes. OpenJarvis already has:

- server-side tool routing;
- a local ToolExecutor;
- skill discovery and overlays;
- subagent/agent types;
- per-channel tool exposure;
- MCP adapters and filters.

This is a **Duplicate** for architecture selection. The useful ideas are plugin boundary discipline, per-channel tool policy and source tagging.

### MCP

OpenClaw's repository includes MCP-specific Docker/e2e scripts and plugin/MCP test lanes. It does not provide a reason to add a second MCP gateway to OpenJarvis. OpenJarvis's existing transport, discovery and server allow/deny filters are sufficient until a concrete cross-server defect is demonstrated.

### Tests and security

OpenClaw's pinned CI has hourly and push/PR validation, Node/Bun lanes, channel contracts, e2e/Docker lanes, Telegram live scripts, MCP scripts, lint and dependency pin checks. The README explicitly treats inbound content as untrusted and recommends pairing, sandboxing and the security guide.

No upstream test result was executed for this plan. `NOT VERIFIED`.

### Dependencies

- Node 24.16+ or 26.1+ runtime requirements;
- pnpm workspace;
- SQLite and PostgreSQL support;
- Vitest 5.0.5;
- Chrome DevTools MCP and cron dependencies;
- multi-platform native dependencies.

Adding OpenClaw as a runtime would create Node/TypeScript, plugin and gateway dependencies unrelated to the local Python/Ollama system.

## 4.2 RustFox

**Official repository:** [chinkan/RustFox](https://github.com/chinkan/RustFox)  
**Verified HEAD:** `49d82d5e2a6b94f429fa7e544e5860cb892a431e`  
**Default branch:** `main`  
**Package version:** `1.0.10`  
**License:** MIT  
**Maintenance:** active; latest inspected commit was pushed on 2026-12-17.

### Verified implementation areas

- Telegram lifecycle:
  [src/platform/telegram.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/platform/telegram.rs)
- Conversation handling:
  [src/conversation.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/conversation.rs)
- Memory/RAG:
  [src/memory/rag.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/memory/rag.rs),
  [src/memory/conversations.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/memory/conversations.rs)
- MCP:
  [src/mcp.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/mcp.rs)
- Skills/subagents:
  [src/skill_tools.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/skill_tools.rs)
- Turn lane isolation:
  [src/turn_gate.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/turn_gate.rs)
- Scheduler:
  [src/scheduler/mod.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/scheduler/mod.rs),
  [src/scheduler/schedule.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/src/scheduler/schedule.rs)
- Telegram tests:
  [tests/telegram_update_injector.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/tests/telegram_update_injector.rs)
- Scheduled-lane test:
  [tests/schedule_interactive_isolation.rs](https://github.com/chinkan/RustFox/blob/49d82d5e2a6b94f429fa7e544e5860cb892a431e/tests/schedule_interactive_isolation.rs)

### Telegram and conversation lifecycle

RustFox uses Teloxide, per-user conversation keys and a `TurnGate` that separates interactive and scheduled turns. It has bounded LLM and scheduled-lane waits and a loop detector.

The TurnGate design is the strongest RustFox idea for OpenJarvis because OpenJarvis has one Telegram bot and one ChannelBridge but scheduled agents can run concurrently. It is an integration pattern to harden the existing scheduler, not a second runtime to add.

### Memory and RAG

RustFox stores conversation history in SQLite and uses optional embeddings plus FTS/vector search. It has query rewriting and retrieval blocks for prompt compaction.

OpenJarvis already has explicit memory, SQLite/FAISS/hybrid retrieval, knowledge graph and BM25 capabilities. A Rust/RustFox memory backend would duplicate existing storage and add a second data authority. No RAG backend replacement is recommended.

### Agent orchestration, Skills and MCP

RustFox exposes named subagents, skill packs and parent-capped tool whitelists. It deduplicates MCP tools at registration, keeping the first tool for each name, and includes a secret/redaction bridge for credentials.

OpenJarvis has equivalent tool and skill filtering. The usable idea is a global duplicate-name policy and MCP source provenance. The Rust code itself should not be ported wholesale.

### Scheduling and notifications

RustFox has persistent cron/one-shot tasks, a dead-letter rerun queue, checkpoint auto-resume, lane waiting and reminder delivery. It also keeps scheduled work from writing into the main chat context.

OpenJarvis already has SQLite task persistence, owner/chat identity, notification dedupe and bounded retry. An improvement is to verify scheduled-lane isolation explicitly and avoid a second scheduler runtime.

### Tests and security

The RustFox CI runs `cargo check`, `cargo fmt --check`, `clippy -D warnings`, `cargo test`, web build/Vitest, and cross-platform sandbox tests. The Telegram injector test uses a mock Bot API and injected update fixtures. The scheduler test verifies that a scheduled run does not capture inbound chat.

The upstream CI pass was not executed here. `NOT VERIFIED`.

### Dependencies

RustFox has a Rust/Tokio/Teloxide/Rusqlite stack, `rmcp`, `sqlite-vec`, FTS5, `tokio-cron-scheduler`, sandbox dependencies and a web SPA. Key security-sensitive dependencies include `zip = 9.0.5`, `reqwest`, `rustls/native-tls`, `keyring`, `aes-gcm` and `fs2`.

The project comments that its dependency floor for `zip` was raised specifically for a known GHSA. A future native-Rust import would require a complete OpenJarvis Python/Rust ABI and build decision. None is recommended for the initial plan.

## 4.3 MIRA

**Official repository:** [taylorsatula/mira](https://github.com/taylorsatula/mira)  
**Verified HEAD:** `4db8c634e12facb8667fcb0c99d11b067562fcbf`  
**Default branch:** `main`  
**Version:** `2026.12.18-2.7.1`  
**License:** AGPL-3.0  
**Maintenance:** active; latest inspected commit was pushed on 2026-12-18.

### Verified implementation areas

- Proactive memory retrieval:
  [lt_memory/proactive.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/lt_memory/proactive.py)
- Hybrid retrieval:
  [lt_memory/hybrid_search.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/lt_memory/hybrid_search.py)
- Requester/user-scoped database gateway:
  [lt_memory/db_access.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/lt_memory/db_access.py)
- Automatic memory extraction:
  [lt_memory/processing/memory_processor.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/lt_memory/processing/memory_processor.py)
- Heartbeat trigger:
  [agents/triggers/heartbeat_trigger.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/agents/triggers/heartbeat_trigger.py)
- Proactive memory trinket:
  [working_memory/trinkets/proactive_memory_trinket.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/working_memory/trinkets/proactive_memory_trinket.py)
- Reminder manager:
  [working_memory/trinkets/reminder_manager.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/working_memory/trinkets/reminder_manager.py)
- Scheduler:
  [utils/scheduler_service.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/utils/scheduler_service.py)
- Reminder tool:
  [tools/implementations/reminder_tool.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/tools/implementations/reminder_tool.py)
- MCP endpoint:
  [cns/api/mcp.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/cns/api/mcp.py)
- MCP client:
  [utils/mcp_client.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/utils/mcp_client.py)
- Authorization:
  [auth/security_middleware.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/auth/security_middleware.py),
  [auth/remote_gate.py](https://github.com/taylorsatula/mira/blob/4db8c634e12facb8667fcb0c99d11b067562fcbf/auth/remote_gate.py)

### Persistent memory

MIRA uses a subcortical pre-response retrieval pass, BM25 plus pgvector, entity hubs, graph traversal, reciprocal-rank fusion, memory scoring and access tracking. Its memory database gateway requires an explicit or ambient user ID and uses RLS/scoped sessions. This is a strong isolation pattern.

It also performs automatic segment collapse and LLM-based long-term memory extraction after inactivity. That is directly incompatible with the mandatory `No automatic memory extraction or unauthorized persistent writes` constraint.

### Proactive notifications

MIRA has opt-in heartbeat briefs, reminder tools, overdue/today reminder rendering and scheduled jobs. Its internal reminder category encourages model-created reminders, which is not suitable unless OpenJarvis retains server ownership and explicit authorization.

OpenJarvis already has persisted notification ownership, dedupe and retry. No MIRA reminder/runtime adoption is recommended.

### Skills, MCP and permissions

MIRA has filesystem-discovered tools, a working-memory trinket system, a single authenticated MCP `check_in` surface and per-user credential scoping. The MCP app self-calls the existing authenticated chat endpoint, preserving one request path.

The remote gate and security middleware are useful patterns, but MIRA's dependency and licensing cost are unjustified for the existing OpenJarvis auth/memory model.

### Tests and security

MIRA source includes protected prompt-injection and tool-batch ceiling probes, plus `pytest` dependencies. The protected battery tests untrusted-content injection, a 120-second hybrid-search ceiling, a parallel tool batch ceiling and a bash guardrail.

No standard CI workflow was found at the common `.github/workflows/ci.yml` path. No upstream test pass was executed here. `NOT VERIFIED`.

### Dependencies

Pinned and exact dependencies include:

- FastAPI, Starlette and Hypercorn;
- Psycopg and pgvector;
- `mcp==2.3.0`;
- APScheduler;
- HTTPX;
- Anthropic SDK;
- Pytest and pytest-asyncio;
- optional Playwright and speech packages.

The mandatory license risk is higher than the technical benefit.

## 4.4 Home Assistant MCP Evaluation

### Built-in Home Assistant MCP Server

Official integration documentation is available at:

- [Home Assistant MCP Server integration](https://www.home-assistant.io/integrations/mcp_server/)

The repository documentation states that it:

- is built on the Assist pipeline;
- exposes entities that were already exposed to Assist;
- supports voice-style device control and understood intents.

This is the appropriate first read-only discovery target because it uses the existing Home Assistant API boundary and exposes no extra privilege surface in OpenJarvis.

### HA-MCP 9.5.0

**Official public repository:** [homeassistant-ai/ha-mcp](https://github.com/homeassistant-ai/ha-mcp)  
**Verified default branch:** `master`  
**Verified tag:** `v9.5.0`  
**Tag object:** `ffe997482029b9d5349ad0f430e394fe14d40195`  
**Peeled commit:** `e7e0f78bb92e500c856ec90d4b5e6d60d4205109`  
**Current HEAD:** `c68aaf7b3f059b95689270356599eedfa21f6d43`  
**Package version:** `9.5.0`  
**License:** MIT

HA-MCP 9.5.0 reports 87 tools and includes:

- read-only mode;
- per-tool enable/disable;
- security-policy/user-approval features;
- entity/device/config discovery;
- backups, updates, app integration, registry operations;
- beta file and YAML editing tools.

The project requires Python 3.14 and FastMCP/MCP packages. It also provides Docker, standalone and in-process installation methods.

### Recommendation

Do not add another MCP runtime or HA-MCP as a parallel service in the initial integration.

Use the existing OpenJarvis MCP loader and `SmartHomeToolPolicy` with only read-only discovery tools:

1. verify the built-in `/api/mcp` endpoint;
2. enumerate tools through `tools/list`;
3. import only read-only tools;
4. verify names and source server;
5. keep writes denied unless routed through the existing T0/T1/T2/T3 approval path.

HA-MCP 9.5.0 may be reconsidered only after:

- the built-in integration is insufficient;
- an exact use case is approved;
- live HA-MCP credentials are available;
- write, file, YAML, backup and restart tools remain outside the Telegram allowlist;
- separate authorization and security review are approved.

## 5. Verified Feature Comparison

| Capability | OpenClaw | RustFox | MIRA | OpenJarvis |
|---|---|---|---|---|
| Telegram poller | Existing: polling lease and persisted offsets | Existing: Teloxide, update handling | Not primary | Existing and more strictly fail-closed |
| One bot/poller | Configurable accounts | Multi-bot possible | Not Telegram-primary | Mandatory existing one-bot path |
| Allowlist | DM pairing, DM/group policy | Non-empty allowed user IDs | Remote gate and auth | Sender/chat/private allowlists |
| Conversation continuity | Session targets, topics | Platform/bot/user conversation | One thread and segment model | SessionStore plus 6-turn prompt cap |
| Context follow-up | Gateway/session routing | Query/context handling | Subcortical rewrite/retrieval | HA follow-ups, explicit memory context |
| Memory | Memory plugin | SQLite/vector RAG | Postgres/pgvector, RLS and extraction | Explicit SQLite memory; legacy auto facts opt-in |
| Corrections | Plugin-dependent | Not verified as explicit | Memory lifecycle and user-model feedback | Explicit deterministic correct/forget/recall |
| RAG | Memory core/plugin | Hybrid/embedding/FTS vector search | Hybrid BM25/pgvector/graph | BM25/dense/FAISS/hybrid/knowledge graph |
| Agent orchestration | Gateway/plugins | Multi-agent mini-loops | Persistent/while-the-cats-away agents | Orchestrator, agents, subagents and tool executor |
| Skills | Skills + ClawHub | Skill catalog and skill tools | Filesystem skill trinkets | Existing skill manager/importer |
| MCP | Plugins/MCP test lanes | Multi-server MCP, OAuth and dedupe | Authenticated MCP endpoint/client | Existing loader/adapters and central policy |
| Proactive work | Cron/hooks | Persistent scheduler/reminders | Heartbeats/reminders | Existing task and notification schedulers |
| Notification dedupe | Gateway/delivery features | Task/history/rerun | Reminder scheduler | SQLite queue, SHA dedupe, 3-attempt bounded retry |
| Approval | Plugin/session policy varies | Human-gate components | Tools/permission modes | T0/T1/T2/T3 and human-only approval |
| License | MIT | MIT | AGPL-3.0 | Repository license: verify before release/distribution |

No public project is a blanket winner. OpenJarvis has stronger implemented requester isolation and approval safety in the exact areas required for this mission.

## 6. Gap Analysis and Capability Classification

Classification uses the requested meanings: Existing, Improve, Missing, Duplicate or Unsuitable.

| Capability | Classification | Evidence and conclusion |
|---|---|---|
| Telegram poller and per-update dedupe | **Existing** | [telegram.py](../../src/openjarvis/channels/telegram.py) already has allowlists, update claims and bounded worker dispatch. |
| Telegram delivery ledger/recovery | **Existing** | [session_store.py](../../src/openjarvis/server/session_store.py) and [channel_bridge.py](../../src/openjarvis/server/channel_bridge.py) persist delivery states and crash recovery. |
| Telegram text and response quality | **Improve** | Hebrew/English state and follow-ups are implemented, but ambiguous generic follow-ups and route observability remain uneven. |
| Scheduled-vs-interactive lane isolation | **Improve** | RustFox provides a demonstrated pattern. OpenJarvis has session locks and owner isolation but no equivalent explicit lane/steering test. |
| Agent orchestration | **Existing** | Orchestrator and tool executor already govern routing and tool calls. |
| Skills | **Duplicate** | Existing `openjarvis/skills` provides discovery, catalog, security and execution. Do not add another registry. |
| Subagents | **Existing/Duplicate** | Existing agent types and skill orchestration already provide delegation. No second orchestration runtime. |
| MCP transport/discovery | **Existing** | Existing Streamable HTTP/stdio transport and include/exclude filters are operational. |
| Cross-server MCP duplicate names | **Improve** | ToolExecutor dict construction can silently make the last tool win. RustFox's keep-first provenance pattern addresses a real demonstrated gap. |
| MCP server authorization | **Existing** | Include/exclude, allowed names and the central ToolExecutor policy exist. |
| Home Assistant built-in MCP | **Existing + Improve** | Built-in `/api/mcp` discovery is documented. Read-only live verification is still needed. |
| HA-MCP 9.5.0 | **Unsuitable for initial adoption** | More capability and privileged config tools than needed; no live credential/test evidence; separate runtime is unjustified. |
| Explicit requester memory | **Existing** | `explicit_memory.db` is 0600, requester-scoped and supports store/correct/forget/list/recall. |
| Automatic memory extraction | **Improve / Mandatory guard** | The legacy service exists and can be enabled; channel code does not publish it and default config is disabled. Preserve this guard; do not enable MIRA-style automatic extraction. |
| RAG retrieval | **Existing** | SQLite/BM25/dense/FAISS/hybrid/knowledge graph backends already exist. |
| MIRA-style memory/RAG | **Unsuitable** | AGPL, Postgres/pgvector and automatic extraction are incompatible with the default architecture and mandatory constraints. |
| Notifications | **Existing** | SQLite queue, dedupe, ownership, 3-attempt retry and ambiguous outcome handling exist. |
| Scheduled task persistence | **Existing** | Both task-store and managed-agent scheduler paths already exist. |
| Multiple scheduler runtimes | **Missing / avoid** | There are task and managed-agent scheduler components but no public runtime should be added. A future hardening change must unify ownership/data flow, not add a third scheduler. |
| Approval and T2/T3 policy | **Existing** | Server-authoritative, payload-digested, requester-bound and terminal-state execution. |
| Telegram 409/429/5xx live behavior | **Improve** | Unit-tested but current live fault injection and current service state are unverified. |
| HanLP | **Duplicate / Keep disabled** | It is not needed for current deterministic/LLM routing and must remain disabled. |
| Voice | **Unsuitable for Telegram** | Existing speech modules are outside the text-only Telegram constraint. No Telegram voice implementation. |

## 7. Integration Evaluation

### 7.1 Telegram Intelligence

**Adoption candidate:** server-side intent/clarification hardening.

- **Source project/component:** MIRA subcortical `lt_memory/proactive.py` as an architectural pattern, and RustFox `src/memory/query_rewriter.rs` plus its RAG compaction pattern.
- **Existing equivalent:** `_try_home_assistant_read`, `_ha_commands`, `smart_home/intents.py`, six-turn prompt history and explicit memory context.
- **Actual gap:** generic follow-ups can still rely on the 4B model; ambiguous entity/room requests need a single clear server-side clarification contract.
- **Expected benefit:** fewer wrong entity actions, fewer redundant tool calls and more consistent Hebrew/English follow-ups.
- **Integration approach:** improve existing intent parsing and route metadata in `channel_bridge.py`, `smart_home/intents.py`, `agents/orchestrator.py` and `_ha_commands.py`. Do not add MIRA memory extraction or a parallel NLU runtime.
- **Dependencies/complexity:** no new runtime dependency; low-to-medium. 4B prompt latency and 120-second budget remain constraints.
- **Security/licensing:** MIRA ideas only; no AGPL code copied. The model remains a proposer, never an approver.
- **Required tests:** Hebrew/English typo, pronoun, room, ambiguity, clarification, wrong-entity and follow-up tests. Add no live write.

**Status:** proposed for later approval, low-to-medium priority.

### 7.2 Agent Architecture

**Adoption candidate:** MCP tool catalog provenance and collision handling.

- **Source project/component:** RustFox `dedupe_mcp_tools_keep_first` in `src/mcp.rs`.
- **Existing equivalent:** `load_mcp_tools_from_config`, `ToolExecutor._tools` dict and include/exclude filters.
- **Actual gap:** ToolExecutor currently maps names to tools with a dict; if an internal and external MCP tool share a name, one can silently replace the other. Cross-server provenance is not preserved.
- **Expected benefit:** no model/tool ambiguity and no MCP server silently shadowing an internal or policy-critical tool.
- **Integration approach:** add a catalog stage that records `(server_name, tool_name, tool object)`, rejects or namespaced-prefixes collisions, and applies existing policy after collision resolution. Built-ins should win or collide fail closed; the choice must be explicit and tested.
- **Affected files:** `src/openjarvis/mcp/loader.py`, `src/openjarvis/system/builder.py`, `src/openjarvis/server/agent_manager_routes.py`, `src/openjarvis/tools/_stubs.py`, MCP tests.
- **Dependencies/complexity:** none in P0; low.
- **Security/licensing:** RustFox MIT; no code copy required. Collision policy is security-critical and must be in ToolExecutor, not model prompts.
- **Required tests:** duplicate across two external servers, collision with a built-in tool, collision with HA tools, collision after include/exclude, startup continuation with a rejected server.

**Status:** highest recommended technical adoption.

**Not adopting:** OpenClaw Gateway, separate plugin runtime or new agent framework. Existing Skills and subagents already cover the feature.

### 7.3 Memory

**Adoption candidate:** none for initial implementation.

- **Existing equivalent:** explicit memory and the legacy SQLite retrieval stack.
- **Actual gap:** retrieval for generic context and memory corrections is already substantial. MIRA-style automatic extraction is not an allowed gap to fill.
- **Expected benefit from MIRA/RustFox patterns:** query rewriting and context capping could improve follow-up retrieval.
- **Why not adopt now:** MIRA AGPL and automatic extraction conflict with mandatory constraints. RustFox RAG duplicates existing retrieval and would add a data authority.
- **Integration approach if later approved:** keep explicit memory as the only Telegram persistent write path; optionally add server-side query rewriting inside `agents/orchestrator.py` and `tools/storage/hybrid.py` with no persistent writes from the model.
- **Affected files:** `server/explicit_memory.py`, `server/channel_bridge.py`, `agents/orchestrator.py`, `tools/storage/*`, not MIRA/RustFox memory packages.
- **Dependencies/complexity:** none for explicit-only; medium if retrieval optimization.
- **Security/licensing:** MIRA AGPL code is excluded. Independent implementation must remain compatible with OpenJarvis licensing.
- **Required tests:** requester isolation, correction supersession, cross-requester recall denial, no model write on Telegram, prompt-injection neutralization, retrieval fallback.

**Status:** no adoption; maintain explicit-only behavior.

### 7.4 MCP and Home Assistant

**Adoption candidate:** read-only built-in HA `/api/mcp` discovery first.

- **Source project/component:** Home Assistant built-in MCP Server integration.
- **Existing equivalent:** OpenJarvis MCP loader, HA tool tagging and `SmartHomeToolPolicy`.
- **Actual gap:** read-only live discovery is not currently accepted in this environment. HA-MCP 9.5.0 remains unverified.
- **Expected benefit:** one existing MCP source, smaller privileged surface, no duplicate server.
- **Integration approach:** add/verify only read-only tools in a test or staging config. Keep all writes behind `ToolExecutor` and T0/T1/T2/T3 policy.
- **Affected files:** `mcp/loader.py`, `system/builder.py`, `smart_home/policy.py`, `tools/_stubs.py`, relevant server tests.
- **Dependencies/complexity:** low for built-in discovery; high for HA-MCP 9.5.0 standalone/in-process deployment.
- **Security/licensing:** built-in integration not copied. HA-MCP 9.5.0 MIT but shares an administrator credential and exposes 87 tools; no HA-MCP privileged tool is enabled initially.
- **Required tests:** tools/list, read-only state/search, unknown/unavailable entities, duplicate names, write rejection, T1/T2/T3 routing, failed discovery fallback.

**Status:** highest recommendation for the next live approval, but read-only and authorized only.

### 7.5 Notifications and Scheduling

**Adoption candidate:** scheduled-lane isolation pattern.

- **Source project/component:** RustFox `TurnGate` and `tests/schedule_interactive_isolation.rs`; MIRA heartbeat/reminder scheduling as architectural evidence.
- **Existing equivalent:** [AgentScheduler](../../src/openjarvis/agents/scheduler.py), [SchedulerStore](../../src/openjarvis/scheduler/store.py), [TaskScheduler](../../src/openjarvis/scheduler/scheduler.py), notification queue in SessionStore.
- **Actual gap:** no explicit regression proving that scheduled work never captures or steers an inbound Telegram turn and that scheduled output remains owner/chat-bound.
- **Expected benefit:** stronger isolation and fewer interrupted/concurrent-turn defects.
- **Integration approach:** add a lane key/capacity check in existing scheduled execution, not a Rust/MIRA runtime. Scheduled execution must carry requester, owner and chat context and must not inherit interactive history.
- **Affected files:** `agents/scheduler.py`, `scheduler/scheduler.py`, `scheduler/store.py`, `server/channel_bridge.py`, `server/session_store.py`.
- **Dependencies/complexity:** none; low-to-medium.
- **Security/licensing:** MIT source patterns; no code copy. T2/T3 policy remains unchanged.
- **Required tests:** scheduled/interactive concurrent execution, owner mismatch, chat mismatch, shared principal, lane busy, crash/restart and notification retry/dedupe.

**Status:** recommended if the next implementation phase includes scheduler/notification work.

**Do not adopt:** MIRA heartbeat prompt-driven reminders or RustFox self-upgrade/voice/second-bot runtime.

## 8. Recommended Architecture

```text
Telegram Update
  -> TelegramChannel allowlist + update claim
  -> ChannelBridge correlation/session envelope
  -> requester/owner/chat resolution
  -> deterministic command/memory/approval routes
  -> JarvisSystem / Orchestrator
  -> ToolExecutor
       -> central capability/security checks
       -> SmartHomeToolPolicy
       -> read-only or approved tool execution
       -> existing MCP/HA adapters

Scheduler / notification event
  -> existing owner-aware scheduler
  -> isolated requester/chat execution lane
  -> existing approval/ToolExecutor path if needed
  -> SessionStore notification queue
  -> existing Telegram send path
```

### Component ownership

| Component | Owner | No new parallel copy |
|---|---|---|
| Telegram poller | `src/openjarvis/channels/telegram.py` | Keep one process/poller |
| Channel routing | `src/openjarvis/server/channel_bridge.py` | Keep one bridge |
| Sessions | `src/openjarvis/server/session_store.py` | Keep SQLite ledger/session ownership |
| Inference | `JarvisSystem` / Ollama | Keep `qwen3.5:4b` |
| Agent routing | `agents/orchestrator.py` | Do not add OpenClaw Gateway |
| Tool execution | `tools/_stubs.py` | Do not let model approve or execute |
| MCP discovery | `mcp/loader.py` | Do not add an MCP gateway |
| HA policy | `smart_home/policy.py` | Sole server-side T0/T3 authority |
| Explicit memory | `server/explicit_memory.py` | Telegram writes remain deterministic only |
| Scheduling | existing task/agent schedulers | No RustFox/MIRA scheduler runtime |
| Notifications | existing SessionStore queue | No new queue service |

## 9. Rejected and Duplicate Features

### Duplicate features

- OpenClaw Gateway/Channel runtime;
- OpenClaw agent harness replacement;
- RustFox second Telegram bot/poller;
- RustFox second memory backend;
- RustFox second MCP runtime;
- MIRA working-memory trinket runtime;
- MIRA Postgres/pgvector memory backend;
- MIRA APScheduler runtime;
- HA-MCP standalone HTTP server in the initial phase;
- New voice implementation;
- New HanLP/NLU runtime.

### Unsuitable features

- MIRA automatic memory extraction;
- MIRA internal reminders created by the model without server authorization;
- MIRA AGPL code or AGPL runtime dependency;
- HA-MCP beta file/YAML/edit/restart tools in Telegram;
- HA-MCP as a shared-credential parallel service;
- RustFox voice/voice-note support;
- OpenClaw parallel Gateway deployment;
- Automatic approval or T3 bulk approval.

### Explicitly not changing

- `qwen3.5:4b`;
- Ollama;
- one existing Telegram bot/poller;
- text-only Telegram;
- HanLP disabled;
- T0/T1/T2/T3 policy;
- T2 human approval;
- T3 never automatically approved;
- requester/sender/chat isolation;
- no unauthorized HA writes or Telegram sends;
- no automatic memory extraction;
- no 120-second live deployment;
- no live fault injection.

## 10. License and Security Risks

### MIRA AGPL-3.0

MIRA is the only one of the three main projects under AGPL-3.0. The plan:

- excludes MIRA source code and AGPL runtime dependencies;
- permits only architectural inspiration in independent code;
- does not copy MIRA prompts, models, processing or database schemas;
- requires legal/repository licensing review before any derivative or AGPL component.

The mandatory "No automatic memory extraction" rule means MIRA's strongest memory feature is also not adoptable.

### MIT projects

OpenClaw and RustFox are MIT. HA-MCP 9.5.0 is MIT. MIT permission does not remove:

- notice requirements if code is copied;
- third-party dependency review;
- upstream security and maintenance risk;
- the need to keep OpenJarvis policy at the execution boundary.

No source code is planned to be copied in P0.

### MCP and authorization

The existing ToolExecutor is the authorization choke point. No MCP server may become a parallel authorization authority:

- MCP write tools remain tagged by server and tool;
- HA writes remain checked centrally;
- tool argument and payload identity remain server-derived;
- T2/T3 approvals remain human-only;
- T3 must never be included in a bulk batch;
- MCP secrets remain in owner-only environment/config files;
- `include_tools`/`exclude_tools` remain whitelist/blacklist controls;
- duplicate or collision is fail-closed.

### Secret handling

No upstream repo dependency or source code was downloaded to the repository. No secret-bearing configuration was printed or changed. Public-source work used only pinned raw files and Git metadata.

## 11. Dependency and Maintenance Risks

| Candidate | Dependency/maintenance risk | Decision |
|---|---|---|
| OpenClaw | Large Node/TypeScript gateway, native apps, PostgreSQL/SQLite options and plugin ecosystem | Reject runtime; reuse only pattern ideas |
| RustFox | Rust/Teloxide/Rusqlite vector stack and a separate binary/scheduler | Reject runtime; reuse lane/dedupe patterns only |
| MIRA | AGPL, Postgres/pgvector, automatic extraction, external model services | Reject code and architecture |
| HA built-in MCP | Existing protocol surface and Assist entity exposure | Prefer read-only discovery |
| HA-MCP 9.5.0 | MIT, Python 3.14, 87 tools, standalone/in-process deployment, privileged config tools | Defer after read-only built-in discovery |

## 12. Prioritized Implementation Plan

This plan applies only after the user approves implementation in a separate response.

### Priority 0 — Security correctness

1. **MCP catalog collision handling**
   - source: RustFox keep-first/dedup and secret bridge ideas;
   - changes: loader/catalog/source provenance plus ToolExecutor collision policy;
   - files: loader, builder, agent-manager routes, ToolExecutor and MCP tests;
   - no new runtime dependency.

2. **Mandatory memory/approval guard review**
   - confirm Telegram never enables automatic memory extraction;
   - confirm memory tools are filtered and explicit commands remain the only Telegram write path;
   - confirm T2/T3 policy has no model-authored approval escape.

### Priority 1 — Reliability and isolation

3. **Scheduled-vs-interactive lane isolation**
   - source: RustFox TurnGate and isolation test;
   - changes: explicit lane identity and owner/chat checks in existing schedulers;
   - files: agent scheduler, task scheduler/store, ChannelBridge, SessionStore;
   - tests: concurrent lane, owner/chat mismatch, busy lane and restart recovery.

4. **Telegram route observability**
   - add route/intent/clarification metadata to existing logs and tests;
   - no new model or external NLU service.

### Priority 2 — User benefit

5. **Hebrew/English contextual clarification**
   - server-side follow-up and ambiguity handling for generic chat;
   - no automatic persistent writes;
   - tests for context, typo, room ambiguity and wrong-entity refusal.

6. **Read-only built-in HA MCP discovery**
   - `/api/mcp` tools/list;
   - read-only tool import only;
   - no HA write or privileged tool.

### Priority 3 — Deferred

7. **HA-MCP 9.5.0**
   - only after a separate security and live-credential approval;
   - evaluate read-only discovery and policy compatibility before any privileged tool.

8. **Retrieval optimization**
   - only if existing OpenJarvis retrieval has a measured Telegram defect;
   - keep existing storage and no second RAG system.

## 13. Proposed Adoption Matrix

| Proposed adoption | Source exact component | Existing equivalent | Actual gap | Benefit | Approach | Risk/cost | Required tests |
|---|---|---|---|---|---|---|---|
| MCP collision policy | RustFox `src/mcp.rs::dedupe_mcp_tools_keep_first` | MCP loader + ToolExecutor name dict | Cross-server/built-in name shadowing | Prevents tool confusion and shadowing | Catalog server provenance, keep/bypass policy, fail closed | Low complexity; MIT; no new dependency | Duplicate server, duplicate built-in, include/exclude, HA collision |
| Scheduled lane isolation | RustFox `src/turn_gate.rs`, isolation test | Agent/task schedulers, session lock | No explicit scheduled/interactive lane test | Prevents cross-talk and overdue steering | Extend existing scheduler context/lane checks | Low/medium complexity; MIT | Concurrent lane, owner/chat mismatch, restart, notifications |
| Server-side clarification | MIRA subcortical architecture + RustFox query rewriting (ideas only) | HA intent/follow-up and prompt history | Ambiguity not consistently resolved | Better Hebrew/English follow-ups | Improve existing intent and route code | Low/medium; no MIRA code; no new runtime | Pronouns, typos, room ambiguity, entity mismatch |
| Read-only HA discovery | HA built-in `/api/mcp` | MCP loader + HA policy | Live read-only discovery unverified | Safe HA state/source discovery | Import only read-only tools, deny writes centrally | Low initially; no separate server | tools/list, state/search, unknown, write denial |

No MIRA code or runtime is adopted.

## 14. Acceptance Criteria

The implementation may proceed only after explicit user approval. Completion requires:

1. the worktree remains clean before changes and preserves all pre-existing modifications/untracked/stashes;
2. `qwen3.5:4b` and Ollama remain unchanged;
3. exactly one Telegram poller remains;
4. Telegram remains text-only;
5. sender, requester, owner and chat isolation remains enforced;
6. T2 requires a human approval;
7. T3 is never automatically approved or bulk-approved;
8. no model-authorized privileged action is possible;
9. no unauthorized HA write or Telegram send occurs;
10. no automatic Telegram/channel memory extraction or model-authorized persistent write occurs;
11. explicit memory remains isolated and supports correct/forget/recall;
12. MCP duplicate names are rejected or namespaced with source provenance;
13. built-in HA `/api/mcp` read-only discovery is verified before write discovery;
14. HanLP remains disabled;
15. no voice implementation is introduced;
16. no 120-second timeout, service restart or production database/config change occurs without separate approval;
17. targeted tests pass;
18. relevant regressions pass;
19. independent security review passes;
20. live success is not claimed without authorized live verification;
21. every remaining unverified behavior is labeled `NOT VERIFIED`.

## 15. Production and Live Verification Limitations

The following remain unverified or unperformed:

- current live `openjarvis-local.service` process and loaded code;
- current live Ollama request behavior;
- live Telegram client-visible receipt;
- live Telegram 409/429/5xx injection;
- live HA discovery and write behavior;
- live HA-MCP 9.5.0 behavior;
- live 120-second timeout behavior;
- live notification retry behavior;
- scheduled/interactive lane behavior under live Telegram updates.

Unit and isolated tests may validate behavior, but they do not prove production success.

## 16. Approval Checkpoint

**The implementation is present but merge readiness is blocked. No commit,
push, merge, deployment or live production action has been performed.**

**Final integration-readiness verdict: `READY WITH DOCUMENTED LIMITATIONS`.**

The feature branch contains uncommitted worktree changes and the source branch
is one commit ahead. The exact-ID/bulk approval and persona-cache findings have
been closed with focused tests; final independent review and integration testing
remain before merge readiness can be confirmed.

Proposed safe merge sequence after blockers are resolved:

1. complete final independent diff/security review;
2. run the relevant server, approval, memory, Telegram, MCP and timeout suites;
3. integrate source commit `2bfdc207` and all source documentation consistently;
4. review and commit the feature worktree only after explicit authorization;
5. run merge-conflict, server and targeted security/Telegram/HA regressions;
6. obtain separate authorization for any live Telegram, HA or production action.

Until then, no commit, push or merge should be executed. Separate approval is
required for each control-plane action:

- commit the feature-branch changes;
- push or publish the feature branch;
- merge the feature branch;
- deploy or restart `openjarvis-local.service`;
- change production configuration, secrets or databases;
- send Telegram messages outside isolated/authorized tests;
- perform live Home Assistant writes or privileged HA-MCP operations.
