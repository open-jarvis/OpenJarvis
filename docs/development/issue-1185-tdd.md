# Issue #1185 TDD evidence

## Source and user journeys

The journeys were derived from issue #1185. An agent handling an inbound
Telegram message can deliver a generated document to that same authorized
conversation, while operators retain explicit filesystem and size controls.
Existing text-only channel delivery remains unchanged.

## RED/GREEN evidence

| Behavior | Test target | Type | Evidence |
|---|---|---|---|
| Per-turn destinations reset and remain isolated across concurrent tasks | `tests/channels/test_delivery_context.py` | unit | RED: missing `delivery_context`; GREEN: focused suite passes |
| The tool exposes no destination, binds the current chat, and validates paths | `tests/tools/test_channel_tools.py::TestChannelSendDocumentTool` | unit/security | RED: missing contract/tool; GREEN: focused suite passes |
| Telegram uses bounded multipart upload with caption and reply reference | `tests/channels/test_telegram.py::TestSendDocument` | unit/transport | RED: missing contract/API; GREEN: focused suite passes |
| Channel dispatch binds and clears the authorized destination | `tests/cli/test_serve_channel_wiring.py` | integration | GREEN: relevant integration suite passes |
| Worker-thread execution preserves the authorized destination | `tests/tools/test_channel_tools.py::TestChannelSendDocumentTool::test_executor_propagates_current_chat_into_worker` | integration | Review reproducer passes after explicit `ContextVar` propagation |
| Upload uses one validated immutable snapshot and blocks secret content | `tests/tools/test_channel_tools.py::TestChannelSendDocumentTool` | security | Symlink escape, snapshot, secret detection, and scanner-failure tests pass |
| Capability, taint, and outbound-audit policy cover document delivery | `tests/security/` focused suites | security | `FILE_READ` + `CHANNEL_SEND`, SECRET sink, and outbound surface tests pass |

RED was recorded in commit `6052fc08`: test collection failed specifically
because `OutboundDocument`, `delivery_context`, and `ChannelSendDocumentTool`
did not exist. The production implementation was added only after that gate.

## Validation

- `uv run --no-sync pytest tests/channels/test_delivery_context.py tests/tools/test_channel_tools.py tests/channels/test_telegram.py -q`
- `uv run --no-sync pytest tests/cli/test_serve_channel_wiring.py tests/channels/test_channel_config.py tests/mcp/test_discovery.py tests/agents/test_tool_resolver.py tests/cli/test_serve_tools.py -q`
- Final focused matrix: 522 passed, 48 platform skips.
- Coverage run: 90% across `delivery_context.py`, `telegram.py`, and `channel_tools.py` before the final security additions.
- `uv run --no-sync ruff check src/ tests/`
- `uv run --no-sync ruff format --check src/ tests/`

The serial full-suite attempt reached an unrelated existing Windows/Rust
failure in `TestLoopGuard.test_identical_calls_blocked`: the Python fallback
does not match the test's Rust-only second-call behavior. A subsequent `xdist`
run was not used as evidence because repository tests are not isolated for
parallel execution. Live Telegram delivery is intentionally not required:
HTTP transport is mocked, while the multipart request and response contract
are verified offline.
