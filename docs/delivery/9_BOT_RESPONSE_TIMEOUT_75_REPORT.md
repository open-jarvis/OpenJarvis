# OpenJarvis - Bot Response Timeout 75 Seconds

**Date:** 2026-12-19
**Branch:** `fix/telegram-response-reliability`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Scope:** Historical source-branch snapshot for source commit
`2bfdc2077f6f319572cb0182a842b2bbbc52dd43`. The current feature branch uses
the required 120-second channel/Ollama budget; the 75-second value is not the
current feature value.

## Change

The channel-facing Ollama response timeout was increased from 60 seconds to
75 seconds.

Changed timeout paths:

- `src/openjarvis/server/channel_bridge.py`
  - `_OLLAMA_REQUEST_TIMEOUT_SECONDS = 75.0`
  - `_system.ask(..., timeout=75.0)`
- `src/openjarvis/system/core.py`
  - Both channel agent paths now pass `timeout=75.0`

Updated capability documentation:

- `docs/delivery/JARVIS_CAPABILITIES.md`

## Regression Test

Updated `tests/server/test_channel_bridge.py`:

- Timeout replies report `75` seconds.
- `mock_system.ask` receives `timeout=75.0`.

Verification:

- `114 passed` across `tests/server/test_channel_bridge.py` and
  `tests/agents/test_utility_commands.py`
- Ruff: passed on all changed Python files.

## Production State

No production restart was performed. The active service still runs PID
`751475` with the previously loaded code. The 75-second timeout becomes active
only after a later authorized service reload/restart.
