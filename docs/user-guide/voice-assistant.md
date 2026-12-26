# Voice Assistant (Hydro)

OpenJarvis can run as an always-on, hands-free voice assistant through the
`voice` channel: the microphone listens continuously for a wake word, the
utterance that follows is transcribed locally, the configured agent answers
with the usual session/memory context, and the reply is spoken through the
local TTS backend. The default assistant name is **Hydro**.

```text
microphone (16 kHz)
  → wake word detection (livekit-wakeword, local ONNX)
  → utterance capture until silence
  → Faster-Whisper transcription (local)
  → JarvisSystem / agent / sessions / memory
  → sentence-split, markup-free speech
  → Kokoro synthesis (local)
  → speaker
```

No audio is ever written to disk: frames live in a bounded in-memory ring
buffer and are discarded as soon as they are processed.

## Requirements

```bash
uv sync --extra speech --extra voice   # or: pip install 'openjarvis[speech,voice]'
sudo apt install libportaudio2 espeak-ng
```

- `speech` provides Faster-Whisper STT and microphone input.
- `voice` provides Kokoro TTS, audio playback, and `livekit-wakeword` for
  wake word inference.
- `libportaudio2` is the system library sounddevice needs for microphone and
  playback.
- `espeak-ng` is used by Kokoro for out-of-dictionary pronunciation.

## Training the wake word model

Wake word detection uses [livekit-wakeword](https://github.com/livekit/livekit-wakeword)
(Apache 2.0). Detection runs fully locally through ONNX Runtime — no account,
no network, no GPU. **Training** the custom model is a one-time step that
generates speech samples through LiveKit Inference TTS, which requires a free
LiveKit Cloud project. Your audio never leaves the machine afterwards; the
generated `.onnx` model is entirely self-contained.

1. Create a free project at [cloud.livekit.io](https://cloud.livekit.io) and
   export the credentials:

   ```bash
   export LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=...
   ```

2. Install the training CLI (Python 3.12+; a CUDA GPU helps — training falls
   back to CPU otherwise):

   ```bash
   uv tool install --python 3.13 "livekit-wakeword[train]"
   ```

3. In an empty directory, generate samples and train. Use `--language fr`
   for French pronunciation:

   ```bash
   mkdir ~/hydro-wake && cd ~/hydro-wake
   livekit-wakeword setup --wakeword "hydro" --language fr --eval
   livekit-wakeword train --wakeword "hydro" --type standard
   livekit-wakeword eval --wakeword "hydro"
   livekit-wakeword export --wakeword "hydro"
   ```

   Training takes roughly 10–20 minutes on a modern GPU. The `eval` step
   reports the false-accept/false-reject trade-off so you can pick
   `wake_threshold` sensibly.

4. Copy the resulting ONNX model and configure OpenJarvis:

   ```bash
   mkdir -p ~/.openjarvis/wake_words
   cp hydro.onnx ~/.openjarvis/wake_words/
   ```

Short wake words trigger more false activations. If "hydro" alone proves too
eager, retrain with a two-word phrase such as "hey hydro" — no code change is
needed, only a different model file.

## Configuration

```toml
[channel]
enabled = true            # only needed for the `jarvis serve` path
default_channel = "voice" # only needed for the `jarvis serve` path
default_agent = "orchestrator"

[channel.voice]
assistant_name = "Hydro"
wake_model_path = "~/.openjarvis/wake_words/hydro.onnx"
wake_threshold = 0.5        # raise toward 0.7 if false activations occur
silence_seconds = 1.2       # trailing silence that ends your turn
follow_up_seconds = 15.0    # reply window without repeating the wake word
startup_timeout_seconds = 8.0
max_utterance_seconds = 30.0
acknowledgement_beep = true

[speech]
backend = "faster-whisper"
model = "small"
language = "fr"
tts_backend = "kokoro"
voice_id = "ff_siwis"       # French Kokoro voice
voice_speed = 1.0
```

## Running

Foreground, dedicated command:

```bash
jarvis hydro --check   # diagnose wake word / STT / TTS / microphone
jarvis hydro           # run the assistant (Ctrl+C to stop)
```

Or embedded in the server with the other channels, when
`channel.default_channel = "voice"`:

```bash
jarvis serve
```

Both paths route voice turns through `JarvisSystem.wire_channel`, so sessions,
memory injection, personas, and the configured agent behave exactly as on the
text channels.

## Behavior notes

- **No self-triggering.** While Hydro speaks, incoming audio is ignored and
  frames captured during playback are discarded by timestamp, so the
  assistant cannot answer its own voice. Interrupting Hydro mid-reply
  (barge-in) is not supported yet.
- **Follow-ups.** After a reply you have `follow_up_seconds` to answer back
  without repeating the wake word.
- **Acknowledgement.** A short beep confirms the wake word was heard; set
  `acknowledgement_beep = false` to disable it.
- **Preroll.** The half second of audio just before detection is kept so the
  first syllables of your sentence are not clipped, and a leading wake word
  is stripped from the transcript.

## Security

Voice is not authentication. Anyone within earshot can trigger the assistant,
and transcription errors are inevitable. Review which tools the voice agent
may use: avoid giving it mutation-capable tools (`file_write`,
`code_interpreter`, shell access) unless you accept that a misheard command
can act on your machine. A read-only tool set (`knowledge_search`, `llm`,
memory tools) is the safe default for a first deployment.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `PortAudio library not found` | `sudo apt install libportaudio2` |
| Wake word never fires | Threshold too high, wrong input device, or model trained for different phrasing — test with `livekit-wakeword listen` |
| Fires constantly | Threshold too low / short wake word — raise `wake_threshold` or retrain a two-word phrase |
| No reply spoken | `jarvis hydro --check` — usually missing kokoro or espeak-ng |
| Hydro hears itself | Fixed by design (timestamp gating); if it recurs, lower speaker volume or use headphones |
