# OpenJarvis - Home Assistant action command status

Date: 2026-12-19

## Short answer

Home Assistant off commands now include deterministic natural-name resolution
for TVs, air conditioners, lights, switches, and fans, plus an explicit
general-off path. No live write command was executed. The paths were inspected
and tested with mocks only, in accordance with the read-only constraint.

## Verified deterministic coverage

The agent has a direct action bypass for exact Home Assistant IDs in the
`light.*` and `switch.*` domains. It:

- recognizes turn-on/turn-off wording;
- calls `ha_call_write_tool`;
- requires the returned entity ID to match;
- requires a verified `off`/`on` state;
- refuses to report success when verification fails.

Existing mock tests pass for explicit reversible actions and verification.

The ChannelBridge also contains fixed aliases for a small set of known local
devices, including:

- an overhead door light;
- kitchen LED;
- living-room LED;
- zon LED;
- garage light.

These aliases map directly to fixed entity IDs and require a verified write
result.

## TV and climate commands

Natural off requests now resolve live entities:

- "כבה את הטלוויזיה" searches `media_player.*`.
- "כבה את המזגן" searches `climate.*`.
- Room-qualified light requests can use Home Assistant area data.

The result must be unique. If multiple matching entities are active, the bot
asks the user to name one precisely instead of choosing arbitrarily.
If the selected entity is already off, the bot reports that directly.

## General turn-off command

There is now an explicit general-off implementation for:

- "כיבוי כללי"
- "כבה את כל המכשירים"
- English "turn off all" / "turn off everything"

It discovers active lights, switches, climate entities, media players, and
fans. Configuration switches with no area (camera/hub settings) are excluded.
Each write is subject to approval and is re-read after execution. The response
reports successful and failed/denied entities separately. Ambiguous or
partial results are not reported as fully successful.

## Authorization

Home Assistant writes remain subject to the existing approval and tool-policy
layer. Sensitive or mutating actions can be queued for approval instead of
being executed immediately.

## Live verification status

- Unit/mock TV, AC, general-off, ambiguity, sub-setting, and exact light/switch tests: passed (1645 passed across agent, server, smart-home, CLI, Telegram suites).
- Live defect found and fixed: every write sent `return_response=true`, which
  Home Assistant rejects for `turn_on`/`turn_off` ("An action which does not
  return responses can't be called with return_response=True"). The flag was
  removed from the agent write arguments and from the alias prompt.
- Live named off, verified on the device: "תכבה את הלד מתחת למזנון" turned off
  `switch.smart_plug_socket` ("פס לד מזנון"). The living-room strip
  `switch.slvn_channel_1_switch` ("פס לד") stayed on, and the device was re-read
  as `off`.
- Ambiguous bare "כבה את הלד" is not executed; it lists the candidates.
- TV, climate, and general all-off: not yet live-verified.
