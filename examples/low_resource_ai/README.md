# Low-Resource OpenJarvis: Local + FreeLLMAPI

This example keeps OpenJarvis and its tools on the laptop, uses a small local model for ordinary prompts, and can route demanding prompts to a remote model through [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi). FreeLLMAPI is a separate, self-hosted OpenAI-compatible gateway; it aggregates the provider keys you configure there behind one local `/v1` endpoint.

It does **not** make a 30B/70B model run quickly on a 12 GB laptop. The remote model's weights and compute stay on the gateway/provider side; the laptop sends a request and receives the response.

## Suggested setup for a 12 GB RAM laptop

- Local engine: Ollama
- Local model: **qwen3.5:2b** (small starter model; OpenJarvis's hardware guide places 2B models in the 5–14 GB RAM tier)
- Remote engine: **FreeLLMAPI** (local gateway, default `http://127.0.0.1:3001/v1))
- Remote model: **auto** (FreeLLMAPI selects a model from the configured provider pool)
- Agent: use **orchestrator** only when you need tools; simple chat can use direct inference

## 1. Install and run FreeLLMAPI

FreeLLMAPI is maintained in its own repository. Follow its [installation guide](https://github.com/tashfeenahmed/freellmapi#quick-start) or [Windows desktop setup](https://github.com/tashfeenahmed/freellmapi#desktop-app). Its local dashboard normally opens at:

```text
http://localhost:3001
```

In the FreeLLMAPI dashboard:

1. Add the provider API keys you are authorized to use on the **Keys** page.
2. Check the fallback chain and available model catalog.
3. Copy the unified FreeLLMAPI API key shown in the dashboard.
4. Keep the gateway running while using OpenJarvis.

FreeLLMAPI's free tier aggregation depends on the providers and quotas currently configured. “Free” does not guarantee unlimited capacity, uptime, or availability; provider limits can change. Some provider accounts or API usage may have age or billing requirements, so involve a parent/guardian where required. Never paste provider keys into chat or commit them to Git.

## 2. Install the local model

Install Ollama for Windows, then in PowerShell:

```powershell
ollama pull qwen3.5:2b
ollama list
```

## 3. Install OpenJarvis

From the OpenJarvis repository root:

```powershell
uv sync
```

The `freellmapi` engine uses OpenJarvis's existing OpenAI-compatible HTTP engine; it does not require the OpenAI/Anthropic cloud SDK extra.

## 4. Configure the FreeLLMAPI connection

In the same PowerShell window where you will run OpenJarvis, set:

```powershell
$env:FREELLMAPI_HOST = "http://127.0.0.1:3001"
$env:FREELLMAPI_API_KEY = "PASTE_YOUR_UNIFIED_FREELLMAPI_KEY_HERE"
```

The engine automatically appends `/v1`, so set the host without the trailing `/v1`. The key is sent as a Bearer token. These variables apply only to the current PowerShell session; set them again in a new terminal. Do not put real keys in source files, screenshots, shared config, or Git.

If your FreeLLMAPI gateway runs on another trusted machine, use that machine's private LAN address instead of `127.0.0.1`. Do not expose an unauthenticated gateway to the public internet.

## 5. Run it

From the OpenJarvis repository root:

```powershell
# Default: local-only unless --allow-cloud is explicitly supplied
uv run python examples/low_resource_ai/low_resource_assistant.py --query "What is 2 + 2?" --verbose

# Allow automatic escalation to FreeLLMAPI for complex prompts
uv run python examples/low_resource_ai/low_resource_assistant.py --allow-cloud --query "Compare two software architectures and explain trade-offs." --verbose

# Force a remote request through FreeLLMAPI (requires explicit opt-in)
uv run python examples/low_resource_ai/low_resource_assistant.py --route cloud --allow-cloud --cloud-engine freellmapi --cloud-model auto --query "Explain the trade-offs of these designs." --verbose

# Force a local-only session for private notes
uv run python examples/low_resource_ai/low_resource_assistant.py --route local --query "Summarize my private notes." --verbose
```

The example defaults to `--cloud-engine freellmapi` and `--cloud-model auto`. You can override the engine/model with `--cloud-engine` and `--cloud-model`. Use `--fallback-local` if an authorized remote request should retry locally after a gateway/provider error.

## How routing works

1. A lightweight complexity classifier inspects the prompt locally.
2. Simple and moderate prompts go to the local Ollama model.
3. Code, demanding maths/reasoning, high-complexity, or long prompts may be routed to FreeLLMAPI **only when --allow-cloud was provided**.
4. **--route local** always overrides automatic routing.
5. **--fallback-local** may retry an already-authorized remote request locally after a remote error. It never escalates a local-only request to cloud.

The selected route, model, engine, and token usage can be displayed with **--verbose**. Prompt text and API keys are not printed in the routing log.

## Use Computer Use tools

This inference example can also run an OpenJarvis agent:

```powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --route local --agent orchestrator --tools computer_status,computer_screenshot --query "Describe the current desktop." --verbose
```

First install/configure the optional MCP server described in [Computer Use](../computer_use_mcp/README.md). The server's input tools remain disabled unless **OPENJARVIS_COMPUTER_CONTROL=1** is explicitly set in the process environment. Keep private windows closed before sending screenshots to any model. For private desktop content, use **--route local**; do not add **--allow-cloud**.

Not every model/provider supports tool calls equally. Use a model known to support tool calling when running an agent.

## Use a more powerful computer without moving your workflow

If you have access to another computer with a stronger GPU, you can keep the chat, tools, files, and UI on the HP laptop while running the model on that other computer.

### A private workstation or home server

Run an OpenAI-compatible inference server such as vLLM or llama.cpp on the stronger computer, then set its private LAN address in your OpenJarvis config:

```toml
[engine.vllm]
host = "http://192.168.1.20:8000"
```

Use the model name exposed by that server:

```powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --allow-cloud --cloud-engine vllm --cloud-model "MODEL_ID_FROM_SERVER" --query "..." --verbose
```

Keep that endpoint on a trusted private network, restrict it with a firewall and authentication where available, and never port-forward an unauthenticated inference server to the public internet.

### Multiple computers

OpenJarvis also documents an Exo engine for distributed inference across multiple compatible devices. It can split work across a group of computers rather than asking the HP laptop to hold the entire model. It requires additional machines and setup; the laptop itself does not gain extra RAM or GPU power.

### Make local inference less demanding

For CPU-only local inference, llama.cpp with a GGUF quantized model is the practical path. Choose a small 2B–4B quantized model, keep the context window modest, and limit generated tokens. More aggressive quantization may reduce memory use but can reduce answer quality. A 7B model may start with some low-bit quantizations, but on this dual-core CPU it is likely to be slow; large 30B/70B models are not realistic as a comfortable on-device workload.

## Important limits

- FreeLLMAPI is a separate service. OpenJarvis connects to its OpenAI-compatible API; it does not install or manage FreeLLMAPI itself.
- Remote inference requires internet access and provider capacity. Free-tier quotas, model availability, and provider terms can change; requests may fail or be rate-limited.
- Data sent to FreeLLMAPI is forwarded to the selected upstream provider. Do not send passwords, private keys, banking information, or confidential material.
- Some providers may require paid usage or age-eligible accounts; follow their terms and involve a parent/guardian where required.
- Local models are slower on CPU-only machines. Smaller quantized weights, short context, and low output-token limits help reduce RAM use, but do not create GPU compute.
- This example routes between two configured engines. It does not split one model's layers across your laptop and a cloud GPU.
- The local model must already be installed and the FreeLLMAPI gateway must be running and reachable.
