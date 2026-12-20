# OpenJarvis

## Intent

OpenJarvis is a local-first personal AI framework ("Personal AI, On Personal Devices"). It provides shared primitives — engines, agents, tools, memory, learning — for building on-device agents, treats energy / FLOPs / latency / dollar cost as first-class constraints alongside accuracy, improves models from local trace data, and calls the cloud only when necessary. It serves as both a research platform and a production foundation.

**User story:** Privacy-conscious individuals and developers run a personal assistant on their own laptop or workstation — chat, a spoken morning digest, deep research, coding help, scheduled monitoring — and reach it from their phone via messaging channels. Researchers use it to benchmark local vs. cloud models on cost and energy.

## Services

All paths under `src/openjarvis/` unless noted.

- `engine/` — inference backends (Ollama, vLLM, llama.cpp, MLX, Apple FM, LiteLLM, cloud)
- `agents/` — agents incl. `morning_digest`, `deep_research`, `orchestrator`, `hybrid/`
- `tools/` — agent tools; `tools/storage/` holds BM25 / FAISS / ColBERT / hybrid retrieval
- `memory/`, `connectors/` — personal-data ingestion (Gmail, Calendar, Oura, Notion, …)
- `channels/` — ~35 messaging integrations (Telegram, Slack, …)
- `server/` — optional FastAPI app + routes (REST, WebSocket streaming, digest API)
- `cli/` — `jarvis` Click commands
- `telemetry/`, `traces/` — energy monitors (NVIDIA/AMD/Apple/RAPL), per-call SQLite telemetry
- `learning/`, `evals/`, `bench/` — optimization (DSPy), eval scorers, benchmarks
- `security/`, `sandbox/` — guardrails, audit log, Docker/WASM sandbox
- `scheduler/`, `daemon/`, `skills/`, `mcp/`, `a2a/`, `speech/`, `workflow/`
- `rust/crates/*` — Rust workspace mirroring core subsystems; PyO3 ext `openjarvis_rust`
- `frontend/` — React web UI; `frontend/src-tauri/` — Tauri 2 desktop app

## Dependencies

- **Python core:** click, rich, httpx, openai, croniter, datasets, ddgs, tomlkit, websockets, nvidia-ml-py, posthog, python-telegram-bot
- **Python extras:** fastapi, uvicorn, pydantic, anthropic, litellm (pinned), vllm, mlx-lm, faiss-cpu, sentence-transformers, faster-whisper, kokoro, dspy, playwright, wasmtime
- **Rust:** tokio, rusqlite, reqwest, rig-core, wasmtime, pyo3 (maturin build)
- **Frontend/desktop:** react 19, vite, tailwind 4, zustand, react-router, recharts, `@tauri-apps/*` plugins

## Build, test, run

```bash
# Build
uv sync --extra dev --extra framework-comparison --extra server
uv run maturin develop --manifest-path rust/crates/openjarvis-python/Cargo.toml
(cd frontend && npm ci && npm run build)

# Test (unit) — mirrors CI
uv run pytest tests/ -n auto -q --tb=short -m "not live and not cloud and not hub" --ignore=tests/integration

# Integration tests
uv run pytest tests/integration tests/test_digest_integration.py -q --tb=short -m "not live and not cloud and not hub"

# Smoke test (real entry point; needs a local config, engines may be unreachable)
uv run jarvis --version && uv run jarvis doctor

# Security checks (mirrors security-sast.yml)
uvx bandit==1.9.4 -r src/openjarvis -lll -iii -f screen -q && uv run --with pip-audit==2.10.1 pip-audit --skip-editable

# Run locally
uv run jarvis            # also: jarvis serve | gui | digest --fresh | doctor
```

Harness wrappers: `scripts/{lint,test,integration,smoke,security,ui-test,code-review,architecture-review,validate-harness}.sh`. Rust: `cargo clippy --workspace --all-targets -- -D warnings && cargo test --workspace` (from `rust/`).

## Key files

- `pyproject.toml` — deps, extras, pytest markers, ruff config
- `src/openjarvis/cli/__init__.py` — `jarvis` entry point
- `src/openjarvis/sdk.py` — Python SDK surface
- `src/openjarvis/core/config.py` — all config dataclasses (incl. `DigestConfig`)
- `src/openjarvis/core/registry.py`, `core/events.py` — component registry + `EventBus`
- `src/openjarvis/server/app.py` — FastAPI app
- `src/openjarvis/system/orchestrator.py` — system orchestrator
- `src/openjarvis/_rust_bridge.py` — Python ↔ Rust bridge
- `frontend/src/App.tsx`, `frontend/src-tauri/tauri.conf.json`
- `REVIEW.md` — repo review conventions; `Makefile` mirrors CI

## Gotchas

- Python 3.10–3.13 only (`<3.14`). `openjarvis-rust` is not on PyPI — build it locally via maturin.
- Rust ≥ 1.88 required. `jarvis gui` needs Node 22+.
- Apple FM (`afm` extra) needs Xcode, macOS 26+, Apple Silicon. Kokoro TTS needs `espeak-ng`.
- Server refuses non-loopback binds unless `OPENJARVIS_API_KEY` is set.
- Env vars: `OPENJARVIS_HOME`, `OPENJARVIS_CONFIG`, `OPENJARVIS_CORS_ORIGINS`, `OLLAMA_HOST`, provider keys, per-channel tokens.
- New components register via `core/registry.py` and emit via `EventBus`; tests mirror the `src/` layout (see `REVIEW.md`).
- Tests needing hardware/keys/network are marker-gated (`live`, `cloud`, `hub`, `nvidia`, `apple`, …) — never remove a marker to make CI run them.
- Logging is stdlib `logging.getLogger(__name__)`; per-call metrics go through telemetry, not logs.
- Render deploy is free-tier with an ephemeral filesystem.

## Architecture rules (summary)

This project follows complexity-management principles (Ousterhout-style). Full rules in [docs/architecture-rules.md](docs/architecture-rules.md).

1. **Deep modules over shallow** — simple interface, powerful implementation.
2. **Hide information, don't leak it** — if changing one module forces changes in another, fix the leak.
3. **Pull complexity downward** — one module slightly more complex beats ten complex callers.
4. **Define errors out of existence** — redefine operations instead of throwing for every edge case.
5. **Comment the why, not the what.**

## How Codex should work on this project

**Design before build.** For any **non-trivial change** (anything beyond a typo, single-line fix, or trivial rename), first run the `design-consensus` skill (`.Codex/skills/design-consensus/`): brainstorm with the developer and proceed only after they explicitly agree to the played-back design. Log how each decision was reached in [docs/DECISION_LOG.md](docs/DECISION_LOG.md) (append-only). When the developer types `/wait-what`, re-pitch with the premise they missed. Then dispatch the orchestrator:

```
Agent(subagent_type="orchestrator", prompt="<the task or feature ID>")
```

The orchestrator owns the feature state machine and routes `architect → (designer for frontend/) → developer → tester → code-reviewer → security-reviewer`, redispatching failed work with exact failure evidence. It refuses to start a feature whose `design.status` is not `agreed` and returns `awaiting_design_agreement`. Subagents and skills live in `.Codex/` (gitignored — local only). For trivial changes, edit directly.

## Feature lifecycle & evidence

State lives in [feature_list.json](feature_list.json): `todo → in_progress → implemented → verifying → verified`, with `blocked` and `deferred` side states. A feature leaves `todo` only once its design is agreed, and is never marked `verified` at implementation time. A command that did not run is never a pass; a zero exit counts only if the intended check executed. If the same criterion fails with identical evidence twice, mark it `blocked` with remediation.

## Definition of Done

Hard gates `scripts/test.sh`, `scripts/integration.sh`, `scripts/smoke.sh`, `scripts/security.sh`, `scripts/architecture-review.sh`, `scripts/validate-harness.sh` (and `scripts/ui-test.sh` if `frontend/` changed) must pass; soft gates `scripts/lint.sh` and `scripts/code-review.sh` must be run and reviewed. A gate that could not run (missing tool, `BLOCKED`) is not a pass. Feature recorded in `feature_list.json` as `verified` with evidence on every acceptance criterion, `docs/` updated when structure/product/reliability changes, harness logs updated. Full list in [clean-state-checklist.md](clean-state-checklist.md).

## Session handoff & progress

Read [session-handoff.md](session-handoff.md) and [claude-progress.md](claude-progress.md) at session start. Before ending, update the handoff and append a session entry to the progress log.

## Quality tracking

Per-feature state, acceptance criteria, and evidence live in [feature_list.json](feature_list.json) (schema v2 — a criterion is `pass` only with a command that exited 0 or a recorded manual observation). The human-readable evidence summary goes in `docs/COMPLETION_REPORT.md` when a complete-project run reaches final acceptance.

## Clean state

Before merging, run through [clean-state-checklist.md](clean-state-checklist.md) — build, architecture, runtime, logging, data integrity, performance, security, repository, scripts.

## Documentation map

- [docs/PRODUCT.md](docs/PRODUCT.md) — intent, user stories, scope
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — harness-level system map (detailed subsystem docs live in `docs/architecture/`)
- [docs/RELIABILITY.md](docs/RELIABILITY.md) — performance baselines, scale, observability
- [docs/architecture-rules.md](docs/architecture-rules.md) — full architecture rules
- [docs/DECISION_LOG.md](docs/DECISION_LOG.md) — append-only record of why design decisions were made (written by the `design-consensus` skill)
- [feature_list.json](feature_list.json) — feature inventory, acceptance criteria, and evidence
- [session-handoff.md](session-handoff.md), [claude-progress.md](claude-progress.md) — session state and log

## Tech stack & deployment

**Stack:** Python 3.10–3.13 (uv, hatchling/hatch-vcs, Click, Rich, FastAPI, Pydantic); Rust 1.88 workspace (17 crates, PyO3 via maturin); React 19 + Vite + TypeScript + Tailwind 4 + Vitest; Tauri 2 desktop; SQLite; Ollama / vLLM / llama.cpp / MLX / Apple FM / LiteLLM / cloud providers.

**Deployment:** PyPI (`uv build && uv publish` on `vX.Y.Z` tags; `.devN` autotags on `main`), Docker images (CPU / CUDA / ROCm / sandbox) in `deploy/docker/`, Render blueprint (`render.yaml`), Tauri desktop installers with auto-update (`desktop.yml`), `install.sh`/`install.ps1`, launchd/systemd/Windows service units, mkdocs site on GitHub Pages.

**Performance targets:** No formal SLOs. Observed baselines in [docs/RELIABILITY.md](docs/RELIABILITY.md).

**Scale targets:** Single user, single local device, local SQLite data. Render deploy is a demo only.
