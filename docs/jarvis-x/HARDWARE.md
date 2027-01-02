# JARVIS X hardware profile

## Current target

The initial target is a Windows 11 laptop with 16 GB system RAM and Intel
integrated graphics. Treat this as a CPU-first system. Intel integrated
graphics does not provide CUDA, so do not configure NVIDIA/CUDA-only
acceleration. GPU acceleration can be explored later if the exact Intel GPU
and supported runtime are identified.

## Practical local inference

- Start with a small instruction model in a 4-bit quantized format.
- Prefer a model around 1B–4B parameters for responsive everyday use.
- Keep context length moderate and close other memory-heavy applications.
- Use a local runtime such as Ollama or another supported CPU-capable runtime.
- Keep cloud inference optional for tasks that need stronger reasoning or
  large context, and only send information permitted by the user's privacy
  settings.
- Benchmark latency and memory use on the actual laptop before choosing a
  default model. Do not promise a particular speed from RAM/GPU alone.

A 7B-class quantized model may be testable on some 16 GB systems, but memory
headroom depends on Windows, context size, runtime overhead and other apps.
It should not be the first default for this machine.

## Offline limits

Local chat, local file analysis and already-installed tools can work offline.
Live web search, cloud model calls, remote APIs and new downloads cannot.
JARVIS X should queue eligible task descriptions and resume them only after
connectivity returns. Queued tasks must still pass normal permission checks
before execution.
