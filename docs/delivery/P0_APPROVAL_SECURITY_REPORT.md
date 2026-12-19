# P0 — Approval security (G-01) report

Date: 2026-12-19 · Branch: `fix/telegram-response-reliability` · Base HEAD: `f8fed2d6`

## Finding G-01 (critical)
`record_decision` and `execute_pending_actions` were model-callable tools that
accepted `approved` / `human_approval` from the model's own arguments. A model
(or prompt injection) could approve and execute its own queued sensitive action.

## Resolution (status: **tested**)
- `HUMAN_ONLY_TOOL_NAMES` in `tools/_stubs.py`: `ToolExecutor` refuses these
  tools (fail closed), hides them from `get_openai_tools()` / `available_tools()`,
  and strips any model-supplied `human_approval`.
- `ToolUsingAgent` drops them from its tool list; `ProactiveAgent` alone keeps
  `execute_pending_actions` internally (policy-driven, never high tier).
- `jarvis serve` no longer builds them, even when `tools.enabled = ["*"]`.
- Human approval remains only via the Telegram `/approve` / yes-id reply and the
  authenticated REST endpoint, both requester-bound.
- `ApprovalStore`: approval window capped at 15 minutes (`MAX_APPROVAL_TTL_MINUTES`),
  payload SHA-256 verified before execution (tampering or legacy rows rejected),
  single-use state machine (pending → approved → executing → executed),
  `approval_audit` table + `list_audit()` recording queue/decision/execution and rejections.
- Channel bridge: an error while processing an approval phrase now replies with a
  failure notice instead of forwarding the phrase to the model.

## Tests
`tests/security/test_approval_self_approval.py` (self-approval blocked, tools hidden,
replay, requester change, expiry, TTL cap, payload tampering, audit trail).
Regression: `tests/tools tests/security tests/server tests/agents tests/cli tests/channels`
→ 5063 passed, 2 pre-existing parametrised cases adjusted (human-only tools are now
rejected before capability evaluation).

## Not done / limitations
- P1–P6 not started (see final status). `orchestrator.py` and
  `tests/agents/test_orchestrator.py` were being modified by another writer during this
  session; they were left untouched and uncommitted.
- Proactive-agent approvals now expire after 15 minutes instead of 24 hours.
- No live Telegram/HA verification performed in this phase.
