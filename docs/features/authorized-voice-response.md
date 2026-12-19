# Two-phase authorized voice responses

Issue [#665](https://github.com/open-jarvis/OpenJarvis/issues/665) defines a
safety boundary for agent-required voice turns: authority work must finish
before generated answer text can be spoken.

## Contract

The contract lives in `openjarvis.speech.authorized_voice` and deliberately
uses two separate services:

1. `AuthorizedVoicePreparer` may call an `AuthorityPreparer`, which can use
   tools, permissions, and side-effect adapters. It emits a fixed progress cue
   and produces either an immutable `ReadyToAnswer` capability or an opaque
   `PendingApproval` token.
2. `AuthorizedVoiceStreamer` accepts only `ReadyToAnswer` and holds only a
   `CommittedSentenceGenerator`. It has no reference to the authority
   preparer, approval store, or tool adapters.

This separation makes the authority boundary structural. A prompt cannot
grant the streaming phase access to an adapter that was never injected.

```text
VoiceTurnRequest
       |
       v
AuthorizedVoicePreparer ----> PendingApproval
       |                       (fixed confirmation prompt only)
       v
ReadyToAnswer
       |
       v
AuthorizedVoiceStreamer ----> committed sentence events
```

## Safety invariants

- No committed sentence is available before preparation returns
  `ReadyToAnswer`.
- A pending approval cannot be passed to the streaming service.
- Progress, confirmation, and failure speech are fixed OpenJarvis-owned
  strings. Request data, tool output, exception details, and model-generated
  rationale are never interpolated into them.
- Preparation outcomes must belong to the same turn as the request.
- A service instance is single-use; invalid lifecycle transitions fail closed.
- Provider or generator exceptions become a generic failure event.
- Cancellation is observable as `CANCELLED` and remains cancellation to the
  caller.

## Committed-sentence streaming with DeepSeek

`openjarvis.speech.committed_sentences.RoutedSentenceGenerator` implements the
streaming phase for issue
[#666](https://github.com/open-jarvis/OpenJarvis/issues/666):

```python
streamer = AuthorizedVoiceStreamer(
    RoutedSentenceGenerator(
        cloud=cloud_engine,          # CloudEngine with DEEPSEEK_API_KEY
        cloud_model="deepseek-v4-flash",
        local=ollama_engine,
        local_model="qwen3:8b",
    )
)
async for event in streamer.stream(ready):
    ...  # event.message is one sentence, event.route says who produced it
```

- `ready.prepared` is `{"messages": [{"role": ..., "content": ...}]}` with
  `system`, `user` and `assistant` roles only. No tool schema is ever sent.
- A sentence is committed as soon as it is complete, while the provider is
  still generating.
- `event.route` carries the label (`Agent · Cloud` or `Agent · Local fallback`),
  provider and model that were actually called.
- The local engine takes over only if DeepSeek fails, or returns nothing,
  before the first committed sentence. The unfinished cloud draft is discarded.
  After that point a provider error fails the turn.

Known limits:

- Sentence boundaries are punctuation followed by whitespace, CJK punctuation,
  or a line break, so abbreviations such as "e.g. " split early.
- Pass the concrete `CloudEngine` and local engine. Wrappers such as
  `MultiEngine` or `InstrumentedEngine` are rejected because they could answer
  from a different provider than the route reports.
- There is no first-sentence timeout: a stalled DeepSeek request does not
  trigger the fallback until the SDK client raises.

## Audio rendering with Gemini Live

`openjarvis.speech.voice_renderer` speaks the committed sentences for issue
[#667](https://github.com/open-jarvis/OpenJarvis/issues/667). Install the
`inference-google` extra and keep one `VoiceRenderSession` per Voice Session:

```python
session = VoiceRenderSession(
    GeminiLiveRenderer(genai.Client(), model=live_model),
    fallback=LocalTTSRenderer(kokoro_backend),
)
await session.start()  # pre-warm
async for item in session.speak(streamer.stream(ready)):
    ...  # VoiceTurnEvent (text) or AudioChunk (audio for the last sentence)
await session.close()
```

- One Live connection serves successive answers. It is configured for audio
  output only, with no tools, and is sent nothing but the committed sentence
  and a fixed instruction to read it verbatim.
- Only `COMMITTED_SENTENCE` events are spoken (lines without letters or digits
  are skipped). Every event is passed through unchanged, text first.
- `session.close()` stops audio, including for an answer in progress.
- Before the answer's first audio byte, a failed connection is reopened once,
  then the local Kokoro backend renders the same sentences.
- After the first audio byte, a failure emits `AUDIO_UNAVAILABLE` once and the
  rest of the answer stays text only. The next answer tries Gemini again.
- Closing or cancelling `speak()` mid-sentence drops the connection, so queued
  audio cannot leak into the next answer. A slow close handshake finishes in the
  background.

Known limits:

- Verbatim reading rests on the instruction. Output is not transcribed and
  compared with the text.
- Gemini keeps the earlier sentences of the session as conversation history.
- The end of a sentence is Gemini's `turn_complete`. Live models that report it
  while still generating (extended thinking) are not supported.
- Text for the next sentence is delivered after the previous sentence's audio.

## Barge-in and action outcomes

`openjarvis.speech.barge_in` covers issue
[#668](https://github.com/open-jarvis/OpenJarvis/issues/668). Keep one
`VoiceTurnCoordinator` per Voice Session and begin an epoch for every user turn:

```python
epoch = await coordinator.begin()  # on new user speech
request = VoiceTurnRequest(turn_id, epoch)  # carry the epoch in the payload
async for event in coordinator.guard(epoch, preparer.prepare(request)):
    ...
async for item in coordinator.guard(epoch, session.speak(streamer.stream(ready))):
    ...
epoch.run_if_current(save_answer)  # raises StaleVoiceTurnError after barge-in
```

- `begin()` invalidates the previous epoch at once, cancels the pending read and
  closes that turn's pipeline, which stops the renderer. It works also while the
  transport is still playing the last chunk it received; discarding audio that is
  already buffered for playback is the transport's job.
- Work that ignores cancellation keeps running, but its events are dropped and
  `epoch.run_if_current` refuses to let it persist or start anything. `begin()`
  waits for it at most `stop_timeout` seconds.
- A renderer failure after the first audio byte is handled by
  `VoiceRenderSession`: no voice switch or replay, text stays visible and
  `AUDIO_UNAVAILABLE` is the recoverable status.
- Start user-approved actions with `start_approved_action(epoch, store,
  action_id, call)`. The `ApprovalStore` row moves from `approved` to `started`
  before the provider is called, then to `executed` or `failed` when the provider
  confirms. Cancelling the turn does not cancel the call. If the call raises or
  the process stops, the row stays `started`.
- Later turns speak `action_outcome_message(action.status)`, a fixed sentence
  per stored status. No sentence says that an interruption cancelled anything.
- A `started`, `executed` or `failed` action cannot be approved or denied again
  (the approval routes answer 409). `ExecutePendingActionsTool` claims each
  action before running it, so it never runs one a voice turn has started. A
  failed run there returns to `approved` for a retry, as before, even if the
  provider may have acted; its message is "not confirmed as done".

Known limits:

- The epoch guard protects only what goes through it. An authority adapter that
  acts without `run_if_current` is not stopped.
- A cancelled DeepSeek or Kokoro call leaves its worker thread to finish.

## Voice turn trace and release gate

`openjarvis.speech.voice_trace` covers issue
[#669](https://github.com/open-jarvis/OpenJarvis/issues/669):

```python
tracer = VoiceTurnTracer(session_id, hash_key=key, sink=write_record)  # final turn
tracer.observe(item)  # every VoiceTurnEvent and AudioChunk
tracer.finish(None if epoch.current else "cancelled")  # also on CancelledError
```

A record has these fields and no others: `session_hash` (HMAC-SHA256), `route`,
`provider`, `model`, `sentinel_verdict`, `sentinel_version`, `phase_ms` (`ready`,
`first_sentence`, `first_audio`, `end`, from the tracer's creation),
`played_boundary`, `outcome`, `error_code`, `tool_ms` and `approval_ms`. Event
messages and audio bytes are never stored. The strings a caller supplies must be
identifiers without spaces, so a sentence is rejected.

`first_audio_report(records)` covers completed, cloud-answered turns with no tool
or approval time. It passes with at least 20 samples, P50 <= 1.5 s,
P95 <= 2.5 s and at most 5% of turns missed (failed or without audio). `release_gate(report, evidence)` returns what still blocks the
rollout: `agent_first_audio`, `safety`, `native_casual_latency`,
`unintended_downgrade` and `live_validation`. Each evidence gate passes only when
it is exactly `True`, so missing evidence blocks.

The Vietnamese benchmark calls paid APIs and is skipped without its keys:

```bash
uv run pytest tests/speech/test_voice_latency_live.py -m live -s
```

Known limits:

- **The latency budget has not been measured.** The benchmark has not been run
  against the real providers.
- Timing starts at preparation, not at a Gemini Live final-turn event, which
  does not exist in OpenJarvis yet. The tool-free authority is a stub, so real
  preparation time is not included.
- There is no Sentinel classifier in OpenJarvis; its two fields stay empty until
  a caller sets them.
- The safety, casual-latency and downgrade gates are inputs: nothing here
  computes them, and no voice rollout flag exists to flip.
- `played_boundary` means audio was handed to the transport, not heard.
- A record does not say which voice spoke, so a turn read by the local fallback
  voice counts toward first audio.

## Current integration boundary

At the time this contract was introduced, OpenJarvis `main` did not contain
the Gated Realtime Voice Service assumed by #665. CLI voice mode runs the
complete agent synchronously and then sends its final text to TTS. Desktop SSE
similarly completes an agent run before replaying response chunks, while
desktop TTS starts after the response finishes.

For that reason this change supplies the reusable domain and service boundary
without claiming Gemini Live, browser VAD, barge-in, or durable approval
integration. Barge-in and durable outcomes are covered above at the service
level; a transport can adopt them without changing the authority invariants.

## Integration requirements

A future realtime transport must:

- construct a fresh preparer and streamer for each voice turn;
- keep tool and permission adapters exclusively in the preparer;
- retain the opaque approval token outside spoken output;
- pass only a `ReadyToAnswer` capability to the streamer;
- map committed sentence events to TTS in order;
- stop playback and discard the turn after failure or cancellation.

