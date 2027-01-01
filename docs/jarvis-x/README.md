# JARVIS X

JARVIS X is an incremental personal-assistant upgrade built on OpenJarvis.
The design is **offline-first and online-enhanced**: local inference and local
tools remain available without a network connection, while internet-dependent
research and cloud providers are used only when connectivity and configuration
allow them.

## Current foundation

The first implementation adds a small, provider-independent routing and action
review layer under `openjarvis.jarvis_x`.

- `ModelRouter` makes an explainable local/cloud/unavailable decision.
- Web research explicitly reports that live internet access is unavailable
  offline; a local model can still help analyse user-provided material.
- `review_action` distinguishes routine, sensitive and destructive actions.
  Routine work is not needlessly blocked. File edits show a warning. Data
  deletion, security-setting changes, software installation and external
  messages require approval.

These primitives do not yet launch models, capture the desktop, or execute
computer actions. They are intended to be connected to the existing OpenJarvis
provider, agent and approval infrastructure in later stages.

## Development sequence

1. Core routing and action review (this change).
2. Connect routing to existing inference engines and add connectivity health.
3. Add a Windows visual-computer adapter with explicit user permissions.
4. Integrate voice and a JARVIS X command-centre interface.
5. Add specialist agents, persistent task state and end-to-end tests.

## Design principles

- Keep the upstream OpenJarvis architecture and existing interfaces intact.
- Prefer local processing when offline or when local-first mode is selected.
- Never claim live web access while offline.
- Keep provider credentials out of source control.
- Explain what an action will do; request approval for high-impact actions.
- Verify completed actions and report failures honestly.
