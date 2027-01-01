# JARVIS X local desktop control

The `LocalDesktopController` adapter provides a small local interface for
screen capture, pointer movement, clicks, text entry, and single-key presses.

## Safety and activation

- Desktop control is **disabled by default**.
- The adapter is not registered as an AI tool in this stage.
- Applications must explicitly construct it with `enabled=True`.
- Before agent integration, each consequential operation must pass through
  JARVIS X action review and the application's approval mechanism.
- Coordinates are checked against the current screen dimensions.
- Click counts, movement duration, typing length, and key-name length are bounded.
- Screen images remain local unless a separate, explicit sharing feature is added.

## Optional Windows dependency

Install PyAutoGUI in the project environment when you are ready to test the
real Windows backend:

```powershell
uv pip install "pyautogui>=0.9.54"
```

The package is imported lazily, so the core project does not require it.
The first real desktop test should be performed locally with the controller
disabled until the user explicitly opts in. A future stage will add a UI
permission toggle, live preview, action logging, and approval-aware tool
registration.
