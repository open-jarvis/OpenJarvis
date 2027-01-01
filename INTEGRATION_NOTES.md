# Integration notes

Target: open-jarvis/OpenJarvis

This contribution keeps the upstream runtime and default configuration unchanged. It adds two optional examples that use existing OpenJarvis extension points.

## 1. Windows Computer Use MCP

Location: examples/computer_use_mcp/

- Local MCP stdio server for desktop screenshots and bounded UI interaction.
- Read-only status, screenshot, cropped screenshot, pointer position, window listing, and bounded wait tools.
- Mouse/keyboard input disabled unless OPENJARVIS_COMPUTER_CONTROL=1 is explicitly set.
- Application launch restricted to Notepad, Calculator, Paint, and Explorer with fixed command arrays and shell=False.
- Keyboard shortcuts and individual keys are allowlisted; text input is limited to 2,000 characters.
- Clipboard text is restored after paste when readable, otherwise cleared.
- No shell execution, arbitrary process launch, file deletion, process termination, or password extraction.

## 2. Low-resource hybrid inference

Location: examples/low_resource_ai/

- Uses the existing OpenJarvis Jarvis SDK and routing complexity classifier.
- Sends simple/moderate tasks to a small local model (default example: qwen3.5:2b).
- Can route demanding prompts to a configured remote engine (OpenAI/Anthropic/Google cloud, Ollama Cloud, a private LAN inference endpoint, or a configured distributed runtime).
- Remote routing is opt-in with --allow-cloud; auto mode remains local without that flag.
- --route local always prevents remote routing. --fallback-local only moves an already-authorized remote request back to local.
- Adds model/token routing visibility and setup guidance without modifying core inference code.

## Validation

- Routing policy: 9 decision scenarios executed in an isolated Python check.
- GitHub branch includes unit tests for both examples and a Windows GitHub Actions workflow.
- The connected GitHub integration did not expose a runnable workflow result during preparation; the first CI run still needs to complete on GitHub.
- Native Windows mouse/keyboard behavior still needs manual validation on a Windows desktop. Unit tests do not control a real desktop.

## Proposed upstream PR

**Title:** Add Windows Computer Use and low-resource hybrid inference examples

The examples are optional and rely on existing MCP and engine interfaces. They do not modify the upstream agent runtime, default engine, model catalog, or installation defaults.
