# JARVIS X local desktop control

JARVIS X now exposes three tools through the OpenJarvis tool registry:

- `jarvis_x_desktop_status` — reports activation and screen dimensions.
- `jarvis_x_list_windows` — lists visible window titles and their screen bounds using read-only Windows APIs; it does not focus windows or inspect their contents.
- `jarvis_x_desktop_screenshot` — captures a PNG and returns base64 image data in tool metadata.
- `jarvis_x_desktop_action` — supports bounded click, pointer move, text entry, and key press actions.

## Safety and activation

- Desktop control is **disabled by default**.
- On Windows, explicitly opt in for the process by setting
  `JARVIS_X_DESKTOP_ENABLED=1`.
- Install the optional PyAutoGUI dependency before enabling the real backend.
- The action tool has `requires_confirmation=True` and requires the
  `computer:control` capability. The screenshot tool requires
  `computer:observe`.
- The application must use OpenJarvis's interactive confirmation callback and
  capability policy. If confirmation is unavailable, the action is not run.
- Coordinates are checked against the current screen dimensions.
- Click count, movement duration, typing length, and key-name length are bounded.
- Do not send screenshots to a cloud model unless the user has explicitly
  enabled that data-sharing route. This tool itself only returns local image data.

## Windows setup

From the repository root:

```powershell
uv sync --extra dev --extra computer
```

For the current PowerShell session only, opt in after the dependency is installed:

```powershell
$env:JARVIS_X_DESKTOP_ENABLED = "1"
```

Restart the JARVIS process after changing the environment variable. To turn it
off again:

```powershell
Remove-Item Env:JARVIS_X_DESKTOP_ENABLED
```

## Current limitations

The tools provide desktop input and screenshot capture, not visual reasoning.
A vision-capable model bridge, application/window discovery, action verification,
live preview, and a user-facing permission toggle are still future work.
Do not describe this stage as a complete autonomous computer operator.
