# Low-Resource OpenJarvis: Local + Remote Models

This example is for computers that can run a small quantized model but cannot run a larger model comfortably. It keeps the OpenJarvis application and tools on the laptop, routes simple work to a small local model, and can send demanding prompts to a remote model only after explicit opt-in.

It does **not** make a 30B/70B model run quickly on a 12 GB laptop. The remote model's weights and compute stay on the provider's servers; the laptop sends a request and receives the response.

## Suggested setup for a 12 GB RAM laptop

- Local engine: Ollama
- Local model: **qwen3.5:2b** (small starter model; OpenJarvis's hardware guide places 2B models in the 5–14 GB RAM tier)
- Remote engine: OpenJarvis **cloud** engine, with a provider API key
- Remote model: set a currently supported model ID from your provider
- Agent: use **orchestrator** only when you need tools; simple chat can use direct inference

## Install the local model

Install Ollama for Windows from [ollama.com](https://ollama.com), then in PowerShell:

~~~powershell
ollama pull qwen3.5:2b
~~~

Verify that Ollama is running:

~~~powershell
ollama list
~~~

Install OpenJarvis from its repository and sync the base environment:

~~~powershell
uv sync
~~~

## Configure a remote model

For the OpenAI/Anthropic cloud engine, install the relevant optional SDKs. For example:

~~~powershell
uv sync --extra inference-cloud
$env:OPENAI_API_KEY = "your-key"
~~~

For Google models, use **uv sync --extra inference-google** and set **GEMINI_API_KEY** or **GOOGLE_API_KEY**.

Alternatively, Ollama supports cloud models through its signed-in local app/API. In that case use **--cloud-engine ollama --cloud-model gemma4:cloud** (or another current cloud model ID from Ollama's catalogue) and sign in with Ollama first. Cloud availability and model names can change; verify them in your Ollama account.

Keep API keys in environment variables, never in source files, config committed to Git, or screenshots.

## Run it

From the OpenJarvis repository root:

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --query "What is 2 + 2?" --verbose
~~~

By default, **all prompts stay on the local engine**. The router never sends anything to a cloud model unless you explicitly add **--allow-cloud**.

Allow automatic escalation for difficult prompts:

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --allow-cloud --query "Compare two software architectures and explain trade-offs." --verbose
~~~

Force a local-only session for private notes:

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --route local --query "Summarize my private notes." --verbose
~~~

Force remote inference (requires explicit consent):

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --route cloud --allow-cloud --cloud-engine cloud --cloud-model gpt-5-mini --query "..." --verbose
~~~

Use Ollama Cloud through the local Ollama endpoint:

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --allow-cloud --cloud-engine ollama --cloud-model gemma4:cloud --query "..." --verbose
~~~

## How routing works

1. A lightweight complexity classifier inspects the prompt locally.
2. Simple and moderate prompts go to the local model.
3. Code, demanding maths/reasoning, high-complexity, or long prompts may be routed to the configured remote model **only when --allow-cloud was provided**.
4. **--route local** always overrides automatic routing.
5. **--fallback-local** may retry an already-authorized remote request locally after a remote error. It never escalates a local-only request to cloud.

The selected route, model, engine, and token usage can be displayed with **--verbose**. Prompt text is not printed to the routing log.

## Use Computer Use tools

This inference example can also run an OpenJarvis agent:

~~~powershell
uv run python examples/low_resource_ai/low_resource_assistant.py --route local --agent orchestrator --tools computer_status,computer_screenshot --query "Describe the current desktop." --verbose
~~~

First install/configure the optional MCP server described in [Computer Use](../computer_use_mcp/README.md). The server's input tools remain disabled unless **OPENJARVIS_COMPUTER_CONTROL=1** is explicitly set in the process environment. Keep private windows closed before sending screenshots to any model. For private desktop content, use **--route local**; do not add **--allow-cloud**.

Not every model/provider supports tool calls equally. Use a model known to support tool calling when running an agent.

## Important limits

- Remote models require internet access and may incur charges or account usage.
- Data sent to a remote model is processed by that provider. Do not send passwords, private keys, banking information, or confidential material.
- Local models are slower on CPU-only machines. Smaller quantized weights, short context, and low output-token limits help reduce RAM use, but do not create GPU compute.
- This example routes between two configured engines. It does not split one model's layers across your laptop and a cloud GPU.
- The local model must already be installed and the configured engine must be reachable.
