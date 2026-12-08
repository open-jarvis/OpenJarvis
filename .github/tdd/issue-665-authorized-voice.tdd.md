# Issue 665 — TDD evidence

## Source and journeys

The journeys were derived from issue #665 and repository exploration; no
external plan file was used.

- As a voice user, I hear generated answer text only after all authority work
  is ready.
- As a voice user awaiting approval, I hear only the fixed OpenJarvis
  confirmation prompt.
- As a security reviewer, I can verify that the committed-sentence service has
  no tool, permission, or authority dependency.
- As an operator, I do not hear private exception or tool details on failure.

## RED checkpoint

Commit: `6ba7f996 test: define two-phase authorized voice contract`

Command:

```text
$env:PYTHONPATH='src'; uv run pytest tests/speech/test_authorized_voice.py -q
```

Result: collection failed with
`ModuleNotFoundError: No module named 'openjarvis.speech.authorized_voice'`.
The test target and repository fixtures loaded successfully; the failure was
the intended missing production contract.

## GREEN checkpoint

Commit: `ef9444d3 feat(speech): add authorized voice response boundary`

The same focused command completed with `10 passed`.

## Test specification

| Guarantee | Test type | Result |
|---|---|---|
| Fixed progress is emitted before authority work completes | Async contract | PASS |
| Pending approval exposes only the fixed confirmation prompt | Security contract | PASS |
| Pending approval cannot invoke the sentence generator | Unit | PASS |
| Committed sentences preserve order and ignore empty chunks | Unit | PASS |
| Streaming has no authority adapter and does not re-enter preparation | Architecture contract | PASS |
| Preparation failures redact private exception details | Security contract | PASS |
| Streaming failures redact provider details | Security contract | PASS |
| Invalid generated values fail closed | Unit | PASS |
| A completed stream service cannot be reused | State-machine contract | PASS |
| Cancellation propagates and records a terminal state | Async contract | PASS |

## Coverage and regression evidence

Focused coverage command:

```text
uv run pytest tests/speech/test_authorized_voice.py \
  --cov=openjarvis.speech.authorized_voice --cov-report=term-missing -q
```

Result: `10 passed`; `93%` statement coverage for
`authorized_voice.py` (121 statements, 9 missed).

Compatibility command:

```text
uv run pytest tests/speech tests/server/test_stream_bridge.py \
  tests/server/test_stream_audio_metadata.py \
  tests/server/test_approval_routes.py -q
```

Result: `150 passed, 31 skipped`. Skips are existing optional-backend tests;
there were no new skipped tests.

Lint and formatting:

```text
uv run ruff check src/openjarvis/speech/authorized_voice.py \
  tests/speech/test_authorized_voice.py
uv run ruff format --check src/openjarvis/speech/authorized_voice.py \
  tests/speech/test_authorized_voice.py
```

Result: PASS after the formatting-only refactor.

## Known integration gap

The repository does not yet contain the Gated Realtime Voice Service assumed
by #665. This change establishes and verifies its two-phase security boundary;
Gemini Live/browser VAD, barge-in epochs, durable outcomes, and transport
wiring remain outside this PR and are tracked by #666–#668.

