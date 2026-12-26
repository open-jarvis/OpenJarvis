# OpenJarvis Computer Use (optional MCP example)

This folder adds an opt-in local desktop-control MCP server for native Windows. It is launched by OpenJarvis through the existing external MCP integration; it does not patch the OpenJarvis agent runtime.

## Tools

| Tool | Purpose | Input flag required |
|---|---|---:|
| **computer_status** | OS, display dimensions, and control state | No |
| **computer_screenshot** | Capture the primary display | No |
| **computer_screenshot_region** | Capture a validated screen rectangle | No |
| **computer_pointer_position** | Read pointer coordinates | No |
| **computer_list_windows** | List visible window titles | No |
| **computer_wait** | Wait 0.1–10 seconds for an interface transition | No |
| **computer_click** | Click a coordinate | Yes |
| **computer_move_mouse** | Move the pointer | Yes |
| **computer_drag** | Drag between coordinates | Yes |
| **computer_focus_window** | Focus one uniquely matched window | Yes |
| **computer_type_text** | Paste Unicode text into the focused field | Yes |
| **computer_press_key** | Press an allowlisted navigation/editing key | Yes |
| **computer_hotkey** | Ctrl+A/C/L/S/V or Alt+Tab only | Yes |
| **computer_scroll** | Scroll a bounded number of wheel steps | Yes |
| **computer_open_application** | Launch Notepad, Calculator, Paint, or Explorer | Yes |

The server deliberately does not expose shell execution, arbitrary process launch, file deletion, process termination, password extraction, or unrestricted keyboard shortcuts. The keyboard and mouse operate on whichever window currently has focus. Keep the screen visible and verify the target window before enabling input.

## Requirements

- Windows 10 or 11 (native Windows, not WSL).
- Python 3.11 or newer.
- uv installed.
- OpenJarvis installed and configured with an agent that supports tools, such as **native_react** or **orchestrator**.

## Install

Recommended: give the example its own environment so its MCP and desktop dependencies stay isolated.

~~~powershell
cd .\examples\computer_use_mcp
uv sync
~~~

Alternatively, install it into an existing OpenJarvis source-checkout environment:

~~~powershell
uv sync
uv pip install --python .venv\Scripts\python.exe -e .\examples\computer_use_mcp
~~~

## Connect to OpenJarvis

Merge one of the following into the existing config.toml; do not create a second [tools.mcp] section.

For a separate example environment (replace the path with the absolute path on your computer):

~~~toml
[tools.mcp]
enabled = true
servers = '[{"name":"computer-use","command":"uv","args":["--directory","C:\\path\\to\\OpenJarvis\\examples\\computer_use_mcp","run","python","-m","computer_use_mcp.server"]}]'
~~~

For an example installed into the main OpenJarvis environment:

~~~toml
[tools.mcp]
enabled = true
servers = '[{"name":"computer-use","command":"C:\\path\\to\\OpenJarvis\\.venv\\Scripts\\python.exe","args":["-m","computer_use_mcp.server"]}]'
~~~

OpenJarvis only offers MCP tools to agents that use tools. If an explicit tool allowlist is configured, include the computer_* tools that should be available.

## Enable input only when needed

Read-only status and screenshot tools work with input disabled. To enable mouse and keyboard input, close OpenJarvis and relaunch it from PowerShell:

~~~powershell
$env:OPENJARVIS_COMPUTER_CONTROL = "1"
jarvis
~~~

The flag is inherited by the MCP subprocess. Omit the variable or set it to 0 for a read-only session. Close that OpenJarvis session when finished.

## Privacy and safety

- A screenshot can expose anything visible on the desktop to the AI model. Prefer computer_screenshot_region when only one window or area is needed; close private chats, password managers, banking pages, and other sensitive windows before using screenshots.
- Input is disabled by default and requires an explicit environment flag.
- Application launch is restricted to four fixed Windows applications and uses shell=False.
- Keyboard shortcuts and individual keys are allowlisted; text input is limited to 2,000 characters per call.
- Clipboard text is restored after typing when it can be read; otherwise the clipboard is cleared so newly typed text is not left there.
- PyAutoGUI's corner fail-safe remains enabled. Move the pointer to a screen corner to abort an in-progress PyAutoGUI action.
- computer_wait is bounded to ten seconds to avoid a tool call sleeping indefinitely.

This is a local automation example, not an operating-system security boundary. Do not leave sensitive sessions focused while input control is enabled.

## Test

From this directory:

~~~powershell
uv sync --extra dev
uv run pytest -q
uv run python -m computer_use_mcp.server
~~~

The server waits for MCP stdio messages; OpenJarvis normally starts it automatically.
