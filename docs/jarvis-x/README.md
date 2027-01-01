# JARVIS X

JARVIS X is an incremental personal-assistant upgrade built on OpenJarvis.
The design is **offline-first and online-enhanced**: local inference and local
tools remain available without a network connection, while internet-dependent
research and cloud providers are used only when connectivity and configuration
allow them.

## Current foundation

- `ModelRouter` makes an explainable local/cloud/unavailable decision.
- `classify_connectivity` represents online, offline and unknown probe states.
- `OfflineTaskQueue` stores deferred task descriptions in SQLite. It does not
  execute queued content; a worker must validate and obtain permissions.
- `review_action` distinguishes routine, sensitive and destructive actions.
  Routine work is not needlessly blocked. File edits show a warning. Data
  deletion, security-setting changes, software installation and external
  messages require approval.

The routing and queue primitives are connected to the existing engine layer.
The desktop adapter is registered as OpenJarvis tools, with explicit opt-in,
bounded input, a confirmation gate for actions, and capability requirements.
Visual interpretation and end-to-end desktop task execution are not yet complete.

## Development sequence

1. Core routing, connectivity state, deferred task queue and action review.
2. Connect routing to existing inference engines and add a bounded connectivity
   probe with clear status.
3. Register guarded desktop observation and action tools in the existing tool system.
4. Add vision-model screenshot interpretation, window/application discovery,
   action verification and a live activity view.
5. Integrate voice and a JARVIS X command-centre interface.
6. Add specialist agents, persistent task state and end-to-end tests.

## Design principles

- Keep the upstream OpenJarvis architecture and existing interfaces intact.
- Prefer local processing when offline or when local-first mode is selected.
- Never claim live web access while offline.
- Keep provider credentials out of source control.
- Explain what an action will do; request approval for high-impact actions.
- Verify completed actions and report failures honestly.

See [hardware guidance](HARDWARE.md) for the current 16 GB Intel integrated
graphics target.


## Desktop control foundation

JARVIS X now includes registered tools for desktop status, screenshot capture, and bounded pointer/keyboard actions. They are disabled by default; actions require confirmation and the `computer:control` capability. See [DESKTOP_CONTROL.md](DESKTOP_CONTROL.md) for activation and safety details. Install the optional backend with `uv sync --extra dev --extra computer`.
