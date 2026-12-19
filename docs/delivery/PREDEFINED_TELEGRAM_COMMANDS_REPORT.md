# OpenJarvis - Predefined Telegram command support

Date: 2026-12-19

## Telegram menu commands

The bot menu defines exactly these nine commands:

| Command | Current behavior | Verification |
|---|---|---|
| `/start` | Returns the Jarvis help/intro text | Unit passed |
| `/help` | Returns the full command list | Unit passed |
| `/status` | Reads live smart-home appliance status | Unit + live REST passed |
| `/lights` | Reads live lights and real switches | Unit + live REST passed |
| `/climate` | Reads live climate entities and states | Unit + live REST passed |
| `/security` | Reads live security/alarm/lock/sensor/camera state | Unit + live REST passed |
| `/pending` | Lists pending approval actions | Unit passed |
| `/approve` | Requires an action ID; with ID, processes approval | Unit usage/ID handling passed |
| `/deny` | Requires an action ID; with ID, processes denial | Unit usage/ID handling passed |

## Other handlers that already exist

These commands are implemented but are not currently in the Telegram menu:

- `/more`
- `/home`
- `/history`
- `/export`
- `/settings`
- `/notify <channel>`
- `/unsubscribe`
- `/sessions`
- `/agents`
- `/agent <id> <action>`

Missing arguments now return concise usage text instead of falling through to
the chat/model path.

## Root-cause fixes

The synthetic `/lights`, `/climate`, `/security`, `/home`, and `/status`
prompts were not all recognized as read-only HA commands. A broad action marker
for `"שנה"` also blocked synthetic read prompts containing `"אל תשנה"`.

Fixes:

- Added explicit recognition for all smart-home status synthetic prompts.
- Added domain inference for `/lights`, `/climate`, and `/security`.
- Removed broad `שנה` substring matching from the action gate.
- Added per-command usage text for `/approve`, `/deny`, `/notify`, and
  `/agent`.
- Shared one Telegram menu definition across command registration and tests.

## Live read-only verification

The final server returned live HA data for:

- `/status`: climate, media, and real switch entities.
- `/lights`: live light/switch entities.
- `/climate`: current climate states.
- `/security`: alarm/control/sensor/camera/lock results.
- `/home`: live smart-home summary.

No live write command was executed during this verification.

## Test evidence

- Broad relevant suite: `1871 passed, 9 skipped`.
- Dedicated command/HA suites: passed.
- Ruff: passed on changed command, policy, orchestrator, and test files.
- Telegram bot menu names: tested by unit test.
- Live Telegram inbound: not yet re-verified in this turn; real `/start`,
  `/help`, `/status`, `/lights`, `/climate`, `/security`, `/pending`,
  `/approve`, `/deny` messages are still required for inbound acceptance.
- Live Telegram bot menu: verified 9 commands registered:
  `start, help, status, lights, climate, security, pending, approve, deny`.

## Remaining limitations

- `/approve` and `/deny` need a real pending action ID for a live execution
  test.
- Live Telegram inbound for the complete menu was not completed in this turn.
- `/notify`, `/sessions`, `/agents`, `/agent`, `/history`, and `/settings`
  are unit-handler verified, but not every live Telegram flow was re-probed.
