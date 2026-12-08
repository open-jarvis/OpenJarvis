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

A review-hardening cycle then added four tests in commit `1c7bf117` for
deeply immutable/data-only ready capabilities and early async-generator close.
Before the implementation changed, the focused target reported `4 failed,
10 passed`: mutable context and authority-bearing objects were accepted, while
early close left services in `PREPARING` or `STREAMING`. The follow-up
implementation made the complete focused target GREEN.

Independent review found that closing the outer stream did not immediately
close a provider-owned async generator. Commit `3bb9c09b` added a reproducer;
it failed because the provider cleanup event remained unset after
`events.aclose()`. The follow-up explicitly closes the inner iterator before
the outer close returns.

The follow-up review then identified synchronous provider construction and
provider-cleanup exceptions as possible redaction bypasses. Commit `ac997d0e`
added three reproducers; all three failed with raw private exceptions. The
guarded construction and two-path cleanup implementation converts operational
failures to the fixed failure event and suppresses details when the transport
is already closing.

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
| Ready context is deeply copied and immutable | Security contract | PASS |
| Authority-bearing objects are rejected from the ready handoff | Architecture contract | PASS |
| Early preparation or streaming close records cancellation | Async contract | PASS |
| Closing a stream releases its provider generator immediately | Resource contract | PASS |
| Synchronous stream-construction failures are redacted | Security contract | PASS |
| Normal provider-cleanup failures become a generic failure event | Security contract | PASS |
| Early-close cleanup failures cannot escape the transport | Security contract | PASS |

## Coverage and regression evidence

Focused coverage command:

```text
uv run pytest tests/speech/test_authorized_voice.py \
  --cov=openjarvis.speech.authorized_voice --cov-report=term-missing -q
```

Result: `18 passed`; `92%` statement coverage for
`authorized_voice.py` (159 statements, 13 missed).

Compatibility command:

```text
uv run pytest tests/speech tests/server/test_stream_bridge.py \
  tests/server/test_stream_audio_metadata.py \
  tests/server/test_approval_routes.py -q
```

Result: `158 passed, 31 skipped`. Skips are existing optional-backend tests;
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

