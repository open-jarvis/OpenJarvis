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

## Current integration boundary

At the time this contract was introduced, OpenJarvis `main` did not contain
the Gated Realtime Voice Service assumed by #665. CLI voice mode runs the
complete agent synchronously and then sends its final text to TTS. Desktop SSE
similarly completes an agent run before replaying response chunks, while
desktop TTS starts after the response finishes.

For that reason this change supplies the reusable domain and service boundary
without claiming Gemini Live, browser VAD, barge-in, or durable approval
integration. Those transports can adopt the contract without changing its
authority invariants; their lifecycle work remains tracked by #666–#668.

## Integration requirements

A future realtime transport must:

- construct a fresh preparer and streamer for each voice turn;
- keep tool and permission adapters exclusively in the preparer;
- retain the opaque approval token outside spoken output;
- pass only a `ReadyToAnswer` capability to the streamer;
- map committed sentence events to TTS in order;
- stop playback and discard the turn after failure or cancellation.

