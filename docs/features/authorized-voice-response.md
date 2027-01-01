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
  audio cannot leak into the next answer.

Known limits:

- Verbatim reading rests on the instruction. Output is not transcribed and
  compared with the text.
- Gemini keeps the earlier sentences of the session as conversation history.
- The end of a sentence is Gemini's `turn_complete`. Live models that report it
  while still generating (extended thinking) are not supported.
- Text for the next sentence is delivered after the previous sentence's audio.

## Current integration boundary

At the time this contract was introduced, OpenJarvis `main` did not contain
the Gated Realtime Voice Service assumed by #665. CLI voice mode runs the
complete agent synchronously and then sends its final text to TTS. Desktop SSE
similarly completes an agent run before replaying response chunks, while
desktop TTS starts after the response finishes.

For that reason this change supplies the reusable domain and service boundary
without claiming Gemini Live, browser VAD, barge-in, or durable approval
integration. Those transports can adopt the contract without changing its
authority invariants; their lifecycle work remains tracked by #668.

## Integration requirements

A future realtime transport must:

- construct a fresh preparer and streamer for each voice turn;
- keep tool and permission adapters exclusively in the preparer;
- retain the opaque approval token outside spoken output;
- pass only a `ReadyToAnswer` capability to the streamer;
- map committed sentence events to TTS in order;
- stop playback and discard the turn after failure or cancellation.

