# OpenJarvis - Master Project Summary

**Document status:** accuracy-reviewed project handover
**Date:** 2026-12-19
**Repository:** `/home/doron/OpenJarvis`
**Branch:** `fix/telegram-response-reliability`
**Release commit:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Scope:** Historical source snapshot. The current feature branch uses the
required 120-second channel/Ollama budget and is reviewed in the final delivery
report.
> **Historical source snapshot — not current worktree evidence**
> This handover describes the historical source snapshot and live state from
> 2026-12-19. The current feature worktree has 114 tracked modified paths and
> 8 untracked paths; do not infer current deployment or timeout state from this
> document.
**Configured model:** `qwen3.5:4b`
**Production host:** Ubuntu 26.04.1 LTS, hostname `HA`
**Production service:** `openjarvis-local.service`
**API:** loopback `127.0.0.1:8000`

## A. Executive Overview

OpenJarvis is a local-first personal and household AI assistant backend.
It combines a FastAPI API, a model/orchestrator, local Ollama inference,
Telegram and other channel adapters, explicit memory, tool execution,
Home Assistant policy enforcement, persistent approval state and a delivery
ledger.

The project is operational enough for local household use, but it is not fully
live-accepted: the Telegram API acknowledgement and delivered ledger state are
verified, while client-visible receipt remains unconfirmed. Live 409/flood/
injected-5xx behavior, live HA discovery/state and live HA writes are also
not verified. API-key revocation is restart-dependent for an already-running
process.

Overall maturity:

- **Production code at HEAD:** core local chat/API, approval/HA policy,
  Telegram delivery recovery and authentication are implemented in commit
  `b2fc53cd62426b518ea62bd5efb9c43fe1718602`.
- **Tested in isolated suites:** these implementations are broadly exercised,
  with suite overlap disclosed below.
- **Live-verified:** health/auth, Ollama chat, Telegram API/ledger and
  notification persistence.
- **Not live-verified:** client-visible Telegram receipt, live 409/429/5xx
  injection and live HA discovery/writes.
- **Working-tree-only:** the 75-second Telegram timeout change.
- **Future/expansion:** iMessage and additional channels.

## B. Project Identity

### Repository and runtime

- Repository root: `/home/doron/OpenJarvis`
- Branch: `fix/telegram-response-reliability`
- Release commit: `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
- OS: Ubuntu 26.04.1 LTS
- Hostname: `HA`
- Python: 3.14.4 observed in the host environment
- uv: 0.13.13 observed
- Working directory for service: `/home/doron/OpenJarvis`
- Service command:
  `jarvis serve --host 127.0.0.1 --port 8000`
- Active live PID: `751475`
- Active start time: `2026-12-19 15:23:56 IST`

The worktree is not clean:

- Four tracked files are modified:
  - `docs/delivery/JARVIS_CAPABILITIES.md`
  - `src/openjarvis/server/channel_bridge.py`
  - `src/openjarvis/system/core.py`
  - `tests/server/test_channel_bridge.py`
- Five untracked report files are present:
  - `docs/delivery/5_FINAL_DEPLOYMENT_LIVE_VERIFICATION_REPORT.md`
  - `docs/delivery/6_FINAL_PRODUCTION_LIVE_ACCEPTANCE_REPORT.md`
  - `docs/delivery/7_FINAL_PRODUCTION_GAP_AUDIT.md`
  - `docs/delivery/8_FINAL_ACCEPTANCE_GAP_AUDIT.md`
  - `docs/delivery/9_BOT_RESPONSE_TIMEOUT_75_REPORT.md`
- This master summary is itself the sixth untracked path.
- No tracked file is staged.

The 75-second timeout follow-up is not live until an authorized service
reload/restart; the active process remains on the 60-second production code
that is present at HEAD.

### Configuration locations

- Runtime root: `~/.openjarvis`
- Config: `~/.openjarvis/config.toml`
- Telegram environment: `~/.openjarvis/telegram.env`
- Sessions: `~/.openjarvis/sessions.db`
- Approvals: `~/.openjarvis/approvals.db`
- Legacy memory: `~/.openjarvis/memory.db`
- Explicit memory: `~/.openjarvis/explicit_memory.db` (lazy-created)
- Agents DB: `~/.openjarvis/agents.db`
- Digest DB: `~/.openjarvis/digest.db`

Secrets are intentionally excluded from this document.

## Production vs Working Tree

- **Production code at HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`.
  It contains the 60-second Telegram request timeout.
- **Live service:** `openjarvis-local.service` is active/running at PID
  `751475`, with start time `2026-12-19 15:23:56 IST`, working directory
  `/home/doron/OpenJarvis`, and `/health` HTTP 200. It was restarted before
  the 75-second worktree changes.
- **Working tree:** four tracked files are modified for the 75-second timeout,
  documentation and test; five report files and this summary are untracked.
- **Deployed state:** the 75-second timeout is **not deployed**.
- **Tested state:** a focused worktree run passed `114` tests across
  `tests/server/test_channel_bridge.py` and
  `tests/agents/test_utility_commands.py`.
- **Live 75-second behavior:** not separately live-tested.

## C. Architecture

### API and application assembly

- FastAPI app assembly:
  - `src/openjarvis/server/app.py`
- HTTP routes:
  - `src/openjarvis/server/routes.py`
  - `src/openjarvis/server/api_routes.py`
  - `src/openjarvis/server/approval_routes.py`
  - `src/openjarvis/server/agent_manager_routes.py`
- API authentication middleware:
  - `src/openjarvis/server/auth_middleware.py`
- WebSocket bridge:
  - `src/openjarvis/server/ws_bridge.py`
- CLI service entry:
  - `src/openjarvis/cli/serve.py`

The application creates the engine, agents, channel bridge, session store,
approval store, tools and MCP integrations, then installs authentication,
CORS, origin guard and timezone middleware.

### Agent orchestration

- Fully wired system:
  - `src/openjarvis/system/core.py`
  - `JarvisSystem`
- Query orchestration:
  - `src/openjarvis/system/orchestrator.py`
  - `QueryOrchestrator`
- Agent loop and tool execution:
  - `src/openjarvis/agents/orchestrator.py`
  - `src/openjarvis/agents/_stubs.py`
- Utility shortcuts:
  - `src/openjarvis/agents/_utility_commands.py`
- Deterministic HA commands:
  - `src/openjarvis/agents/_ha_commands.py`
- Deterministic intents:
  - `src/openjarvis/smart_home/intents.py`

The orchestrator shares a wall-clock request budget across model/tool execution
and returns a specific timeout result instead of silently succeeding.

### Model and inference

- Configured model: `qwen3.5:4b`
- Ollama host: `http://127.0.0.1:11434`
- Current datetime tool:
  - `src/openjarvis/tools/current_datetime.py`
- Calculator:
  - `src/openjarvis/tools/calculator.py`
- Safety: calculator has integer-size, pow, arity and round limits.

The model is not a human approver. Approval tools are excluded from the channel
agent and model approval decisions are ignored.

### Tools and MCP

- Tool registry:
  - `src/openjarvis/tools/__init__.py`
- Tool executor and guard:
  - `src/openjarvis/tools/_stubs.py`
- MCP adapter:
  - `src/openjarvis/tools/mcp_adapter.py`
- MCP discovery:
  - `src/openjarvis/mcp/loader.py`
  - `src/openjarvis/server/agent_manager_routes.py`

Every HA MCP tool is intended to pass through the central policy, including
name-based detection and lazy discovered tools.

### Telegram

- Adapter:
  - `src/openjarvis/channels/telegram.py`
- Channel orchestration:
  - `src/openjarvis/server/channel_bridge.py`
- Delivery ledger/session store:
  - `src/openjarvis/server/session_store.py`
- Channel status route:
  - `src/openjarvis/server/routes.py`

Telegram inbound flow:

1. Bot API update arrives.
2. Sender/chat allowlists are checked.
3. Update ID is claimed/deduplicated.
4. Durable received row is created.
5. Processing, response generation and send stages are recorded.
6. Telegram API success/failure/unknown is persisted.

Delivery states:

- `received`
- `processing`
- `reply_generated`
- `send_attempted`
- `delivered`
- `delivery_failed`
- `delivery_unknown`
- `interrupted`
- `ignored`

Terminal states cannot regress to pending/approved. Unknown sends are never
blindly re-posted.

### Sessions and identity

- Session store:
  - `src/openjarvis/server/session_store.py`
- Channel requester principal:
  - `telegram:user:<sender>` plus chat identity
- Shared/unknown principals fail closed for personal approval and memory writes.

The Telegram channel stores update receipts and delivery ledger data, while
session history records channel conversation state.

### Explicit memory

- Implementation:
  - `src/openjarvis/server/explicit_memory.py`
- Memory tools:
  - `src/openjarvis/tools/memory_manage.py`
  - `src/openjarvis/tools/user_profile_manage.py`

Memory writes occur only after explicit store/correct/forget/recall commands.
Persistence is read back before a success/saved claim. Context is labeled and
neutralized before model injection.

The dedicated explicit store is `~/.openjarvis/explicit_memory.db`, created
lazily and isolated by requester. It has no dedicated REST memory endpoints;
channel handling is deterministic for explicit save/correct/forget/recall
commands and never delegates those writes to the model.

The live configuration separately uses the legacy SQLite backend
`~/.openjarvis/memory.db` with `agent.context_from_memory=true`. Legacy context
or fact injection is therefore enabled on REST/chat and general orchestrator
paths that honor that setting. Channel routing instead injects an explicitly
labeled explicit-memory block and disables model context injection; channel
legacy memory writer tools are filtered.

REST exposure is not the same as explicit memory: `/v1/memory/store`,
`/search`, `/stats`, `/config`, and `/index` operate on the legacy backend.
Shared API-key principals are rejected; direct loopback is namespaced as
`rest:local`. No live explicit-memory write or legacy REST memory write was
performed during the verification work.

### Approval system

- Store:
  - `src/openjarvis/tools/approval_store.py`
- Execution lease:
  - `src/openjarvis/tools/approval_execution.py`
- Human approval parser:
  - `src/openjarvis/tools/proactive_tools.py`
- REST routes:
  - `src/openjarvis/server/approval_routes.py`

State flow:

`pending -> approved -> executing -> executed | not_executed | failed | uncertain`

Terminal outcomes do not return to pending/approved. A new command and a new
human approval are required for uncertain or failed side-effect recovery.

REST approval requires API-key authentication and direct-loopback identity for
personal approvals. A shared key/remote caller cannot approve personal actions.

## D. Implemented Capabilities Matrix

| Capability | Implementation | Test status | Live status |
|---|---|---|---|
| FastAPI REST | `server/app.py`, `server/routes.py`, `server/api_routes.py` | IMPLEMENTED + TESTED | LIVE HEALTH/AUTH VERIFIED |
| Ollama/qwen3.5:4b | config, engine and Ollama integration | IMPLEMENTED + TESTED | LIVE CHAT VERIFIED |
| Telegram polling | `channels/telegram.py` | IMPLEMENTED + TESTED | LIVE CONNECTED; live send verified |
| Telegram delivery ledger | `session_store.py`, `channel_bridge.py` | IMPLEMENTED + TESTED | LIVE ROW VERIFIED |
| 75-second Telegram timeout | `channel_bridge.py`, `system/core.py` | WORKTREE TESTED (`114 passed`) | NOT DEPLOYED; LIVE PID 751475 LOADS 60s |
| 409 conflict handling | telegram adapter | TESTED; live 409 untested | LIVE NOT VERIFIED |
| 429/5xx retry semantics | telegram adapter | TESTED | LIVE INJECTION NOT VERIFIED |
| Session continuity | session store/bridge | IMPLEMENTED + TESTED | LIVE RECEIPTS VERIFIED |
| Explicit memory | `explicit_memory.py` | IMPLEMENTED + TESTED | NOT LIVE WRITES |
| Human approvals | approval store/routes/bridge | IMPLEMENTED + TESTED | ACTIVE; legacy row fail-closed |
| T1/T2/T3 HA policy | `smart_home/policy.py` | IMPLEMENTED + TESTED | LIVE WRITE NOT VERIFIED |
| Calculator/current datetime | tool modules | IMPLEMENTED + TESTED | LIVE SHORTCUT VERIFIED |
| Notifications | session store/bridge | IMPLEMENTED + TESTED | QUEUE SENT RECORDS VERIFIED |
| API-key auth | auth middleware/routes | IMPLEMENTED + TESTED | LIVE NO/BAD/VALID VERIFIED |
| MCP discovery | mcp loader/routes | IMPLEMENTED + TESTED | LIVE HA credentials unavailable |

## E. Telegram

The Telegram adapter:

- Authorizes private-chat sender/chat allowlists.
- Deduplicates update IDs.
- Reads text-only requests from the authorized chat.
- Normalizes response length and Markdown behavior.
- Records delivery outcomes and Telegram message IDs.
- Exposes channel status and delivery counters.

The live update is:

- Update `503836322`
- Correlation `tg-503836322`
- State `delivered`
- Message ID `261`
- 1 accepted chunk
- no delivery failure or unknown state

Client-visible receipt remains unconfirmed. API acknowledgement and persistent
ledger evidence prove acceptance, not visual receipt.

## F. Security and Authorization

### API authentication

Precedence:

1. Explicit argument
2. `OPENJARVIS_API_KEY`
3. `[server.auth].api_key` in config

The effective key is resolved once when the FastAPI app is assembled, then
copied into `app.state.api_key` and the `AuthMiddleware` instance snapshot.
It is not reread from config by later requests.

The live process uses the configured key and has no `OPENJARVIS_API_KEY`
environment override; no-key, wrong-key and valid-key HTTP behavior has been
verified live. `revoke-key` rewrites `[server.auth].api_key`, but the running
middleware retains its startup snapshot. Immediate revoke/rotation therefore
requires reload/restart or an explicit in-process revocation mechanism.

### Requester identity

- Telegram: `telegram:user:<sender>`
- Direct loopback REST key: `rest:local`
- Remote/shared bearer key: `rest:key:<sha>`
- Shared/synthetic/unknown identities cannot approve or execute personal actions.

### HA policy tiers

- T0: reads; no write approval
- T1: exact allowlisted reversible light/switch/climate operations; immediate
- T2: medium approval; 15-minute approval TTL
- T3: locks, alarms, automation, scripts and destructive/configuration actions;
  high approval; 10-minute approval TTL

Approval TTL is separate from the execution lease:

- General approval rows never exceed `MAX_APPROVAL_TTL_MINUTES = 15`.
- T2 HA approval expires after 15 minutes.
- T3 HA approval expires after 10 minutes.
- An approved action that is claimed for execution has a 300-second (5-minute)
  lease. If it is abandoned, the result becomes `uncertain`, never retryable;
  it is not an approval TTL or expiry.
- T2 batches contain only exact T2 action IDs and payload digests.
- T3 actions are never included in bulk T2 approval batches.

Temperature validation:

- 18-28 C
- all climate payload fields
- NaN/inf/null/string rejection
- no silent clamp

## G. Home Assistant

Implemented:

- Central `SmartHomeToolPolicy`
- ToolExecutor choke point
- Lazy MCP discovery tagging
- Exact entity targeting
- Group/area/list smuggling rejection
- Readback reconciliation
- Terminal `executed/not_executed/failed/uncertain` outcomes

Live verification:

- NOT VERIFIED: no live HA credential pair or authenticated read-only result
- HA HTTP unauthenticated probe returned `401`
- No live HA write was performed

## H. Ollama and Model

- Configured model: `qwen3.5:4b`
- Ollama host: `http://127.0.0.1:11434`
- Model availability: live `qwen3.5:4b` present
- Live chat response: HTTP `200`, content/choices present
- Tool routing remains server-authoritative
- The model cannot create/approve human approvals or execute outside policy

## I. Verified Test Evidence

Latest separate runs:

- Security/deployment focused: `2081 passed`
- Telegram delivery/recovery: `428 passed`
- Server/channels/sessions: `2909 passed, 2 skipped`
- Security/HA/tools/agents/CLI/server/channels/sessions: `7222 passed, 139 skipped`
- Broad non-live backend: `11856 passed, 233 skipped, 20 deselected`
- Evals/bench non-live: `670 passed, 6 skipped, 14 deselected`
- Config/tools/utility: `167 passed`
- HA/policy/routing targeted report: `552 passed`
- Worktree 75-second timeout focused run:
  `114 passed`
- Changed-Python Ruff: passed

These are overlapping run outputs, not additive or independent test populations.
For example, the 428 Telegram run is contained conceptually within the broader
server/channel suites, and the 2909 server/channel/session run is narrower than
the 7222 security/HA/tools/agents/CLI/server/channel/session run. The 11856
broad run is a later/replacement broad suite, while evals/bench is intentionally
separate and connector/live suites are external. No total passed count should
be obtained by adding these rows. Live connector and engine/skills failures are
separate from the pass counts and are baseline/reproduced credential or
inference-infrastructure failures, not code regressions.

Live/external baseline:

- 5 connector live failures
- 8 Gemma/skills live failures
- The failures reproduced on the baseline export and are credentials/inference
  infrastructure failures, not code regressions.

## J. Known Limitations

1. API-key revocation is restart-dependent for an already-running process.
2. Client-visible Telegram receipt is not independently confirmed.
3. Live Telegram 409/flood/5xx injection was not performed.
4. Live HA discovery/state was unavailable without authenticated credentials.
5. No live HA write was performed.
6. Legacy pending approval row has no payload digest and is fail-closed.
7. Legacy `memory.db` context injection and `/v1/memory` REST exposure remain
   a separate configuration and data boundary from the explicit memory store.
8. A 75-second bot response timeout now exists in worktree code but was not
   live-restarted in the previous activation state.
9. No live write to the dedicated explicit-memory store has been verified.

## K. Architecture Decisions

- Personal/household assistant, not public multi-tenant.
- Telegram is primary.
- Qwen `qwen3.5:4b` remains selected.
- Human approval is server-authoritative.
- T1 exact allowlisted reversible writes are immediate; successful writes require
  readback verification.
- T2 medium approval expires after 15 minutes; T3 high approval expires after
  10 minutes.
- T3 can never be bulk-approved; bulk batches are exact T2-only payload sets.
- Approved execution uses a separate 300-second lease; abandoned leases settle
  as uncertain and are never blindly retried.
- AC range 18-28 C.
- No automatic channel memory extraction: channel persistence is limited to
  explicit deterministic memory commands.
- HanLP remains disabled.
- Text-only operation.
- iMessage is future/optional.
- Initial utility tools: date/time and calculator.

## L. Roadmap

### Priority 1

- Deploy the working-tree 75-second timeout only after explicit restart
  authorization.
- Add immediate API-key revoke/reload or one-process revocation epoch.
- Obtain live Telegram client-visible receipt evidence.
- Obtain an authorized HA credential pair, then verify read-only discovery/state.
- Verify an HA service write only with authorization and server-policy coverage.
- Perform live 409/429/5xx fault injection only in isolated test processes.
- Decide and document the legacy `memory.db` migration or removal boundary
  and whether `/v1/memory` REST exposure remains an intentional supported API.

### Priority 2

- Improve operational dashboards for delivery state and auth status.
- Add structured deployment rollback automation.
- Expand client-visible notification diagnostics.

### Priority 3

- iMessage integration.
- Additional channels.
- Broader model benchmarks and optional engines.

## Open Decisions and Dependencies

- **75-second deployment:** requires an explicit restart/reload authorization;
  no live timeout or production behavior can be assumed until it is deployed.
- **API-key revocation:** requires a product decision between restart/reload,
  hot-reload support or a shared in-process revocation epoch.
- **Telegram live acceptance:** visual receipt and fault-injection evidence
  require separate authorization and a non-production or isolated test path.
- **Home Assistant:** read-only discovery, live state and writes remain blocked
  on authenticated local HA credentials and explicit write authorization.
- **Legacy memory:** retain and document REST exposure, or migrate/remove
  `memory.db` rows and data. Explicit memory remains a separate, requester-
  isolated SQLite store.
- **Test totals:** preserve suite-level counts and overlap; do not report any
  derived aggregate by addition.
- **Live external infrastructure:** connector and engine/skills baseline gaps
  depend on credentials and available inference infrastructure.

## M. Instructions for Future AI Agents

1. Read this document before repository work.
2. Verify branch, HEAD and service state before assuming production code.
3. Do not repeat completed suites without a concrete change or failure.
4. Do not change model, auth, HA policy or Telegram polling without approval.
5. Do not perform live HA writes or send Telegram messages outside the
   authorized private chat.
6. Preserve uncommitted, untracked and parallel-agent work.
7. Never print secrets or private IDs.
8. Never claim client-visible Telegram receipt from API/ledger evidence alone.
9. One owner per file, with independent review for security changes.
10. No commit, push, reset, clean, stash, rebase or merge without explicit
    authorization.

## N. Deployment and Diagnostics

Service commands:

- Start/restart: `systemctl --user restart openjarvis-local.service`
- Status: `systemctl --user status openjarvis-local.service`
- Health: `curl -s http://127.0.0.1:8000/health`
- Channel status: authenticated `/v1/channels/status`
- Models: authenticated `/v1/models`

Logs:

```bash
journalctl --user -u openjarvis-local.service --since "today" --no-pager
```

Secrets and private IDs must be redacted before reports or logs are shared.
