# claude-progress.md -- Session Log

> Append a new session entry at the end of every session. Never overwrite previous entries — this is an append-only log.

## OpenJarvis

### Session 1 -- 2026-10-04T11:48:47Z

**Duration**: {{TODO: approximate duration}}
**Goal**: Scaffold the Claude Code agent harness for the existing codebase.

**What was done**:
- Generated `CLAUDE.md`, `.claude/agents/` (orchestrator, architect, developer, tester, code-reviewer, designer), `scripts/` gates, `docs/` harness docs, `feature_list.json` (20 inferred features), quality-tracking files.

**Decisions**:
- Architecture review scoped to files changed vs. `origin/main` — over a full-repo scan — because the existing codebase would always fail the LOC threshold.
- Gate reports written to `.claude/reports/` — over repo-root dotfiles — because `.claude/` is already gitignored.

**Issues**:
{{TODO: any blockers, bugs, or unexpected problems. "None" is fine.}}

**Benchmark Results** (if applicable):
None.

**Next session**: {{TODO: one-line orientation for what comes next.}}

### Session 2 -- 2026-10-04T12:40:00Z

**Duration**: ~45 minutes
**Goal**: Refresh the harness to generate-agent-harness 1.1.0.

**What was done**:
- Added the security-reviewer agent, design-consensus and wait-what skills, `docs/DECISION_LOG.md`, and the smoke / security / validate-harness gates.
- Regenerated the six agents from 1.1.0 templates with project edits re-applied; ported honesty fixes into `scripts/architecture-review.sh`.
- Migrated `feature_list.json` to schema v2 (all features `implemented`, design `pending`); deleted `evaluator-rubric.md` and `quality-document.md`; wrote `.claude/harness-manifest.json`.

**Decisions**:
- None appended to `docs/DECISION_LOG.md` (no product or architecture design decisions this session; harness-level choices are in `session-handoff.md`).

**Issues**:
- `scripts/test.sh` fails in this environment: `fastapi` missing (server extra not installed) — 7 failed, 3 errors.
- `scripts/security.sh` fails: pip-audit reports 24 known vulnerabilities in 7 packages; secret scan BLOCKED without `gitleaks`.

**Benchmark Results** (if applicable):
None.

**Next session**: Install the server extra, rerun `scripts/test.sh`, then triage pip-audit findings.

### Session 3 -- 2026-10-04T13:00:00Z

**Duration**: ~45 minutes
**Goal**: F-021 — tech-focused morning digest at 07:00 IST with an Indian female voice.

**What was done**:
- Added F-021 to `feature_list.json`; recorded agreed decisions D-001 to D-004 in `docs/DECISION_LOG.md`.
- `news_rss` connector: optional `keywords` filter (whole-word, case-insensitive, 30-item scan window, 5 per feed); connectors API passes and validates `keywords`. New tests in `tests/connectors/test_news_rss_keywords.py` and `tests/server/test_connectors_router_news_rss.py`.
- Gate environment: installed the server extra, rebuilt `openjarvis_rust`, bumped 7 vulnerable packages in `uv.lock` (incl. `datasets` 4.5.0 to 5.0.1), installed `gitleaks`, added a fingerprinted `.gitleaksignore`, updated the `claude` CLI to 2.1.289.
- User config: `[digest]` in `~/.openjarvis/config.toml`, `~/.openjarvis/connectors/news_rss.json` (4 tech feeds + keywords), scheduler task for `0 7 * * *` Asia/Kolkata.

**Decisions**:
- D-001 to D-004 (full feature flow; filter in the connector; Cartesia Indian-English voice; 07:00 Asia/Kolkata).
- D-005: accept the existing router size and connector import debt flagged by architecture-review; the LLM audit is still required.
- Added `.env.example` (Cartesia key + voice ID) for the user to fill in.
- Switched the LLM stages of architecture-review and code-review from `claude -p` to `cursor-agent -p --mode ask` (read-only). The audit then caught duplicated keyword validation in the router and a split scan-window decision in `news_rss.py`; both fixed. Code review also led to: keywords kept when the UI saves feeds only, matching on full tag-stripped descriptions.
- F-022: `jarvis connect notion` dead-ended ("No OAuth provider configured"). Added `paste_token_hint` (declared on `BaseConnector`, set on notion/slack/granola) and a hidden-input token prompt in the CLI that saves via `handle_callback` (D-006). Architecture audit prefers `auth_type = "token"`; user kept the design (D-007). Logged F-023 for the web UI keeping pasted tokens in memory only.

**Issues**:
- F-021 is `blocked`: Cartesia key and Gmail/Notion/Google Calendar sign-in need the user; `scripts/architecture-review.sh` fails on pre-existing size/import debt in `connectors_router.py` and `news_rss.py`, and its LLM audit cannot authenticate (`claude login` needed).

**Benchmark Results** (if applicable):
None.

**Next session**: After the user sets `CARTESIA_API_KEY`, connects accounts, and runs `claude login`, pick the voice ID, run `jarvis digest --fresh`, rerun architecture-review, and resolve the static-debt decision.

### Session 4 -- 2026-10-11T10:30:00Z (orchestrator, F-024)

**Goal**: F-024 — scheduled digest actually runs at 07:00 and is spoken aloud (D-008 to D-013).

**What was done**:
- `jarvis scheduler start` is now the real runner: `OnDemandSystem` builds a fresh system per run (credentials.toml injected, config cache cleared), slots are claimed with a compare-and-set before running, the run log stores text plus a new `outcome` column (additive migration), and `run_now` handles manual `run-task`.
- `scheduler.allowed_agents` / `allowed_tools` (empty = deny). Tools are enforced process-wide in `ToolExecutor.execute` (`security/tool_allowlist.py`), refusals publish `CAPABILITY_DENIED`.
- Per-task `misfire_grace_minutes` (digest: 180). `DigestAutoplay` listener + `digest.autoplay` (default false); shared `speech/playback.py`.
- launchd service: `jarvis scheduler start --install/--uninstall`, `jarvis scheduler status`; plist via plistlib, no secrets, KeepAlive {SuccessfulExit: false}; fcntl lock.
- `uv.lock`: fsspec 2026.6.0, multidict 6.9.1 for new pip-audit CVEs.

**Gates**: test, integration, smoke, security, validate-harness, lint pass; code-review ran (no blockers); architecture-review FAILS (pre-existing oversize files touched: config.py, tools/_stubs.py, tests/operators/test_operators.py; LLM audit non-converging after 5 rounds).

**Next session**: user decision on architecture-review; AC-006 manual check (install service, recreate digest task, set allowlists + autoplay, listen).

### Session 5 -- 2026-10-11T11:00:00Z (main session, F-021 voice + F-024 install)

**Goal**: Wire the Cartesia voice, find why the 07:00 digest never ran, and get it running and spoken.

**What was done**:
- Verified the Cartesia key and voice (Kiara - Joyful Woman, Indian-English female) and set `digest.voice_id`. Fixed: retired Cartesia model `sonic` → `sonic-3`; digest CLI false "audio available" on an empty path; playback cut off because the CLI exited without waiting. Added regression tests.
- Found the 07:00 task had never run (no runner; `scheduler start` was dry-run). Ran design-consensus for F-024 (D-008 to D-013), orchestrator built it (Session 4).
- D-014: removed the 500-line check from architecture-review at the user's request. D-015: accepted F-024 run-outcome audit points as debt. Fixed the audit's persona-order leak (`checkout_persona_dir()`).
- Installed the scheduler service on the user's Mac, set allowlists and `digest.autoplay`, recreated the 07:00 task with a 3-hour grace window, and ran a live one-off scheduled digest that played on its own.

**Issues**:
- `tests/security/test_data_boundary_audit.py` (3 tests) fails when `CARTESIA_API_KEY` is exported; gates run with it unset.
- Architecture-review exits 1 only on accepted debt (D-005 imports, D-015 audit).

**Benchmark Results** (if applicable):
None.

**Next session**: Get the user's listening confirmation (F-021 AC-005, F-024 AC-006), mark both verified, then design "text me the digest".

### Session 5b -- 2026-10-11T11:20:00Z (review follow-ups, F-024)

**What was done**: Acted on the code and security reviews. Missed-run lateness now counts from the latest scheduled slot (a weekend asleep no longer skips Monday's digest); schedule math shares one cron-slot helper; digest CLI uses one show-and-play helper; persona name validated before the install copy; launchctl calls time out; owner-only log/lock dirs; `install` retries bootstrap while launchd unloads the old job (a live reinstall had failed with exit 5 and left no scheduler running). Service reinstalled and running.

**Gates**: all pass except architecture-review (news_rss imports, D-005); its LLM audit now PASSes.

**Next session**: user listening confirmation → mark F-021 and F-024 verified.

### Session 6 -- 2026-10-11T11:42:00Z (close-out: D-016, D-017, verification)

**What was done**:
- User confirmed by ear that the scheduled 16:13 digest played, so F-021 AC-005 and F-024 AC-006 pass.
- D-016: dropped the import-count gate. D-017: paid down the D-015 debt (orchestrator): `RunOutcome`/`RunRecord`, intent-based launchd plist, and `accepts_pasted_token` drives `jarvis connect`.
- Blank pasted tokens are rejected.
- `SystemBuilder` and `jarvis operators logs` now use `open_default_store()`, which fixed an architecture-audit FAIL.
- `jarvis operators logs` fixed (it called the nonexistent `get_runs`). Outcome colours are shared via `cli/_run_outcome.py`.
- F-022 criteria restated for D-017.
- F-021, F-022 and F-024 marked `verified`.

**Gates**: all hard gates pass on the final tree (test 9153, integration 50, smoke, security, validate-harness, architecture-review with LLM PASS). Lint passes; code-review ran with no blockers, and its follow-ups are listed in session-handoff.md.

**Issues**: `tests/server/test_deep_research_tools_wiring.py` is flaky once under xdist (worker-thread timing), unrelated to this branch.

**Next session**: confirm the first real 07:00 run on 2026-10-12; design-consensus for "text me the digest".

### Session 7 -- 2026-10-11T17:15:00Z (design-consensus: F-025 WhatsApp business updates in the digest)

**What was done** (design only, no source changes):
- Interviewed the user on adding WhatsApp as a digest source. Found that the existing export-based `whatsapp` connector never connects in the digest (`digest_collect` builds connectors with no arguments) and that the Baileys bridge stores nothing and risks the user's number.
- Inspected the installed WhatsApp Mac app's databases read-only. Only schemas and aggregate counts were read, no message contents. `Biz/Biz.sqlite` marks business accounts: 82 of 454 one-to-one chats have a certified business name and 117 have a business profile only. Template-style messages (type 19) keep their text in a protobuf blob.
- Agreed design D-018 to D-026:
  - A new `whatsapp_desktop` connector reads the Mac database for business chats only. Certified names are included automatically, and profile-only chats need approval.
  - Transactional scope, with redaction of sensitive details. Processing is local only, and Cartesia gets redacted lines.
  - Its own WHATSAPP section after Calendar.
  - The app is opened before the digest, with a staleness warning.
  - `jarvis whatsapp review`.
  - The source fails closed.
- Recorded F-025 (design agreed, todo) and F-026 (web review UI, todo) in feature_list.json; updated docs/ARCHITECTURE.md, docs/PRODUCT.md and docs/development/roadmap.md.

**Gates**: not run, because only docs and trackers changed. `feature_list.json` parses.

**Next session**: dispatch the orchestrator for F-025, starting with the type-19 decoding spike and a check that the launchd scheduler service can read WhatsApp's Group Container.

### Session 7b -- 2026-10-11T17:30:00Z (spikes F-027, F-028)

**What was done**:
- Created the spike tickets F-027 and F-028; F-025 now depends on both. Ran both read-only and with masked output; the scripts and findings are in `docs/spikes/whatsapp/`.
- F-027: template messages decode without a schema.
  - The body is at `24.1.6` in 66 of 68 messages.
  - The header is at `24.1.2`, the footer at `24.1.7`, buttons at `24.1.8.*`, and the template ID at `24.6`.
  - Meta's template category `UTILITY`/`MARKETING` is at `24.7`, on seven message types.
  - The `LID.sqlite` pair table is empty.
- F-028: a real launchd job using the scheduler's uv Python 3.13 read `ChatStorage`, `Biz` and `LID` with no prompt and no Full Disk Access. The temporary job was removed afterwards.

**Gates**: validate-harness passes. Only docs, trackers and spike scripts changed; the spike scripts are outside lint and security scope.

**Agreed afterwards**:
- D-027: `MARKETING`-category templates are dropped before the local model runs.
- D-028: profile-only senders of `UTILITY` templates are pre-approved and stay reviewable.
Both are folded into F-025's summary and its criteria AC-002 and AC-004.

**Next session**: dispatch the orchestrator for F-025.

### Session 8 -- 2026-11-01T13:45:00Z (design-consensus: OpenShell sandboxing; spike F-029)

**What was done**:
- Interviewed the user about running agents in OpenShell sandboxes. Agreed D-029 to D-038:
  - Every agent run goes into a single-use sandbox from a warm pool of two, owned by the host.
  - Model calls go through the OpenShell inference gateway to OpenJarvis `/v1`.
  - All tools run inside the sandbox, with short-lived, minimum-permission tokens.
  - Policies are generated from config; memory goes in as a read-only snapshot.
  - The run fails closed when OpenShell is unavailable.
  - The work is split into a spike plus four features.
- Added F-029 (spike) and F-030 to F-033 to feature_list.json.
- Ran spike F-029 against OpenShell 0.0.21 with Podman 6.0.2, using only dummy credentials. Findings are in `docs/spikes/openshell/FINDINGS.md`:
  - The gateway needs a rootful Podman machine, and OpenShell's doctor does not detect this.
  - The `python` community image is not public; `base` is 1.13 GB and took 29 min to pull.
  - With a cached image, creating a sandbox takes ~2 s and an SSH round trip ~20 ms.
  - Deny-all is enforced from the first command. Live policy changes work but take 2–10 s, and rules match resolved binaries.
  - Providers cannot be attached after creation, and their credentials never enter the sandbox: the proxy substitutes them in headers and URL query strings, not in bodies.
  - The inference gateway works through `host.openshell.internal`, and telemetry recorded the call. The gateway forces a single model.
  - Deletion is asynchronous, with ~35 s of pod termination.
  - OpenShell can't build `Dockerfile.sandbox` as-is, and any image needs a `sandbox` user.
- F-029 is `verifying`, with evidence on all five acceptance criteria.

**Gates**: `scripts/validate-harness.sh` passes. Only docs, trackers and spike scripts changed.

**Next session**: design-consensus to revisit D-031, D-034 and D-037; then plan F-030.

### Session 8b -- 2026-11-01T14:30:00Z (design-consensus: revise D-031, D-034, D-037 after spike)

**What was done**:
- Ran architect and security-reviewer design reviews of the spike findings.
- Ran follow-up checks:
  - Provider credentials are substituted on every allowed host, with no per-host off switch.
  - Python trusts the OpenShell CA through `SSL_CERT_FILE`.
  - The 34 s first SSH was a one-off.
  - The rootful Podman VM mounts `/Users` read-write.
- Agreed and recorded D-039 to D-043, which supersede D-034, D-031 (plus D-030's fixed size) and D-037:
  - Connectors run on the host.
  - One keyed pool, sized per agent.
  - A slim, dedicated image.
  - A dedicated Podman machine with no mounts.
  - A separate gateway key on a pass-through endpoint.
- Updated F-030, F-031 and F-032 in feature_list.json, and added a revision note to the local spec.

**Gates**: `scripts/validate-harness.sh` passes. Only docs and trackers changed.

**Next session**: plan F-030.

### Session 9 -- 2026-11-01T14:15:00Z (F-030 test-first; F-029 verified; PR #1)

**What was done**:
- Built the first part of F-030 test-first (red-green-refactor):
  - The policy generator.
  - The keyed pool, with background refill. Live testing showed the synchronous refill made warm claims take 2 s; they now take 0.05 s.
  - The OpenShell command-line wrapper.
  - The runner, which fails closed, and `shared_runner()`.
  - The sandbox config fields.
  - `agents/factory.py` `build_agent()` at all 11 agent construction sites, with a guard test.
  - `SystemBuilder` wiring.
- Found that the existing `ContainerRunner` was built but never used, so `[sandbox] enabled` had no effect. The developer chose a single factory (D-044) and wiring it in now, failing closed until F-031 (D-045).
- Live checks against the OpenShell gateway:
  - The adapter and runner work end to end, and no `oj-` sandboxes are left behind.
  - An agent built by the factory under `runtime = "openshell"` ran in a sandbox and returned the expected missing-entrypoint error.
- Opened [PR #1](https://github.com/sdivanji88/OpenJarvis/pull/1) on the fork, with base `morning-digest`.
- Moved F-029 to `verified` on developer sign-off.

**Gates**:
- Full unit suite: 9222 passed. 3 failed in `test_data_boundary_audit.py`; they fail the same way without this branch's changes.
- `scripts/validate-harness.sh` passes.
- The other Definition of Done gates have not been run yet. F-030 is not complete.

**Next session**: F-030 in-sandbox entrypoint and slim image, then doctor checks.

### Session 10 -- 2026-11-02T14:50:00Z (F-030 completed and verified)

**What was done**:
- Pre-flight checks (`sandbox/openshell_preflight.py`), shown as `jarvis doctor` rows. A missing, rootless or stopped machine, a disconnected gateway, or a missing image refuses runs; runs re-check and recover without a restart. Mounted host folders only warn (D-046, developer's choice).
- Sandbox names carry the owner PID. Startup cleanup removes only sandboxes with a dead owner, so other live processes keep theirs.
- Migrated the gateway to a dedicated rootful `openshell` Podman machine with no host mounts (D-046). The image was rebuilt there; the build script now removes older images.
- User guide `docs/user-guide/openshell-sandbox.md`, added to the mkdocs nav.
- Fixes found by live checks:
  - With OpenShell down, shutdown logged a traceback; it now skips cleanup when pre-flight never passed.
  - The image row blamed the image when the gateway was down; it now says it cannot check.
- Patched dependency advisories inherited from the base branch (D-047) and rebuilt the image as `openshell/sandbox-from:1793630675`.
- Live evidence:
  - `jarvis ask` and `jarvis chat` ran inside `oj-` sandboxes.
  - Runs were refused with the gateway stopped and with the image missing, and recovered after a gateway restart.
  - Doctor showed 4 ok rows on the dedicated machine, and a fail plus a mounts warning on the default machine.
  - A SIGKILLed owner's sandbox was removed at the next start, while the live owner's sandbox was kept.

**Gates** (final tree, Cartesia env unset):
- Hard gates, all exit 0:
  - security: pip-audit no known vulnerabilities, bandit, gitleaks.
  - test: 9257 passed.
  - integration: 50 passed.
  - smoke, architecture-review, validate-harness.
- Soft gates: lint is clean. Code review flagged the filelock major bump; the Python 3.10 unit failure set is identical with the old and new lock.

**Next session**: F-031 (gateway key and pass-through model endpoint, D-043).

### Session 11 -- 2026-11-22T15:30:00Z (F-025 evidence; blocked, not verified)

**Goal**: Record verification evidence and Definition of Done gates for F-025. No new feature code.

**What was done**:
- WhatsApp unit command: 88 passed, exit 0. AC-001 through AC-008 recorded as `pass` with that command.
- Hard gates run. `test.sh` first exited 1 (server extra missing); after `uv sync --extra dev --extra framework-comparison --extra server`, rerun exited 0 (10383 passed, 106 skipped). `integration.sh` exit 0 (50 passed, 7 skipped). `smoke.sh` exit 0.
- `security.sh` exit 1 twice, same gitleaks hit: `tests/tools/test_fx_macro.py:17`, fingerprint `40c542c3c1c8b4a8799de444b3585032124e8c69:tests/tools/test_fx_macro.py:generic-api-key:17` (on `origin/main`, not this diff). Bandit and pip-audit passed.
- `architecture-review.sh` exit 1 twice. LLM audit FAIL both times (digest_collect imports agents.whatsapp_digest; dual WHATSAPP assembly; button_texts dropped). `radon` is not on PATH, so complexity was not measured.
- `validate-harness.sh` first exit 1 (gitignored `CLAUDE.md` and `.claude/` harness files missing from the worktree). Exit 0 after those local files were copied from the primary checkout, and exit 0 again after the `feature_list.json` edit.
- Soft gates: `lint.sh` exit 0; `ruff format --check` would reformat `tests/speech/test_tts_backends.py` (not F-025). `code-review.sh` exit 0 and was reviewed.
- `docs/PRODUCT.md`: removed the stale open questions on template decode and launchd permission. `docs/ARCHITECTURE.md` already matched the implementation.
- F-025 status set to `blocked` with remediation. Not marked `verified`.

**Decisions**:
- None. No design change this session.

**Issues**:
- F-025 cannot be verified until security.sh and architecture-review.sh pass. See `session-handoff.md`.

**Benchmark Results** (if applicable):
None.

**Next session**: Fingerprint the fx_macro test fixture, fix the WhatsApp layering and button_texts metadata, rerun the two failing gates.

### Session 12 -- 2026-11-29T13:50:49Z (F-025 unblocked and verified)

**Goal**: Clear remaining F-025 blockers and finish verification.

**What was done**:
- Added known gitleaks fixture fingerprint to `.gitleaksignore` (`tests/tools/test_fx_macro.py:17` on `origin/main`).
- Fixed architecture findings by consolidating WHATSAPP ownership under agent path:
  - `digest_collect` no longer imports agent WhatsApp logic or assembles WHATSAPP section.
  - Morning digest uses a single high-level merge entrypoint in `whatsapp_digest`.
  - Added `WhatsAppSectionContext` to narrow section-builder inputs.
- Ensured connector metadata includes decoded `button_texts` for classifier/redaction input.
- Stabilized flaky/host-dependent tests:
  - Cleared cloud API env vars in local-engine model classification test.
  - Relaxed MLX host-hint assertion to tolerate Rich wrapping.
- Re-ran all hard gates on the final tree; all passed:
  - `scripts/test.sh`, `scripts/integration.sh`, `scripts/smoke.sh`,
    `scripts/security.sh`, `scripts/architecture-review.sh`,
    `scripts/validate-harness.sh`.
- Ran soft gates:
  - `scripts/lint.sh` (only unrelated format item in `tests/speech/test_tts_backends.py`).
  - `scripts/code-review.sh` (report reviewed).

**Outcome**:
- F-025 moved from `blocked` to `verified` in `feature_list.json`.
- `session-handoff.md` updated to reflect verified status and gate outcomes.

**Next session**: F-026 (`todo`) or next product priority.

## 2026-12-06T11:42:21Z — F-034 recursive harness started

**Goal**: Native Harness²-style morning-digest harness improver (F-034 / D-049).

- Spec + plan written under gitignored `docs/superpowers/`.
- Branch `feature/recursive-harness-morning-digest` created.
- Feature `F-034` marked `in_progress` with design `agreed`.
- SDD ledger at `.superpowers/sdd/progress.md`.

**Next**: Task 1 (config + paths) via TDD implementer subagent.

## 2026-12-06 — F-034 Tasks 1–14 implemented (SDD)

- All 14 plan tasks complete with per-task review Approved.
- `uv run pytest tests/learning/harness2/` → 67 passed.
- F-034 status `implemented` (AC-004 pass). AC-001/002/003/005 pending live/manual evidence before `verified`.
- Branch: feature/recursive-harness-morning-digest

**Next**: Final branch review; optional hard gates; live `jarvis harness2 run --dry-night` for remaining ACs.

## 2026-12-20 — Claude Code marketplace lookup

`claude plugin marketplace list` confirmed both Anthropic sources. No plugin changes.

## 2026-12-20 — Morning digest recovery

Installed cached en_core_web_sm 3.8.0 in the repo venv and restarted launchd after the scheduler stalled. Verified the Dec 20 manual digest and 41.5 seconds of non-silent Kokoro audio. Next digest due Dec 21 at 07:00 IST. An exact uv sync may remove the unpinned model. Scheduler status returned running and the overdue slot was recorded as missed. Ran jarvis digest --fresh --text-only and verified the new database record and WAV with soundfile.

## 2026-12-20 — Digest model dependency review

Model pin design pending explicit agreement. Proposed a Darwin-only default dev dependency for en-core-web-sm 3.8.0 with an official uv source. Verified that Explosion publishes checksum_whl in the model metadata. No dependency files changed yet.

## 2026-12-20 — Codex terminal lookup

Confirmed --approve-for-me in Codex CLI 0.179.0. No configuration changes.

## 2026-12-20 — Digest model pin

F-035 (D-050) approved and implemented on fix/pin-digest-spacy-model. Plain and full macOS syncs installed en-core-web-sm 3.8.0. Verified offline bm_george speech, lock hash and wheel metadata. Plain sync can still remove Kokoro. Use the full voice, dev, framework-comparison and server extras for the scheduler.

Integration passed after the Rust build. Smoke, architecture review and harness validation passed. All five unit failures reproduced after removing the model from the isolated environment. Security flagged setuptools and one history finding. Lint reported 80 errors. Headless review could not fetch metadata, which we independently verified. F-035 remains blocked on repository gates.

## 2026-12-20 — Harness² scheduler check

Harness² status check on Dec 20 confirmed a scheduled catch-up skipped for lack of a digest within seven days. The new digest qualifies for Dec 21 at 02:00 IST. No night run triggered or active tree changed during this check.

## 2026-12-20 — GitHub MCP login

GitHub declined dynamic client registration. The existing header returned HTTP 401 during initialization. No configuration changes.

## 2026-12-20 — Local agent files

Updated .gitignore and unstaged nine additions. Git reports both directories as ignored.
