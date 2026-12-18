# OpenJarvis - /status fix report

Date: 2026-12-18

## Reported issue

Telegram `/status` returned:

`לא נמצאו מכשירים דולקים או פועלים כרגע.`

The same live Home Assistant data included active climate and appliances.

## Root cause

The `/status` command was converted into a synthetic natural-language prompt:

`תן סיכום קצר בעברית של מצב הבית החכם: תאורה, מזגנים, אזעקה וחיישנים חשובים.`

That prompt was not recognized by `looks_like_homeassistant_read()`, so it fell
through to the model/agent path instead of the deterministic live
Home Assistant read path.

## Fix

- Added `/status` and smart-home status-summary intent recognition to
  `looks_like_homeassistant_read()`.
- `/status` summaries now use the real appliance domain set:
  lights, switches, climate, covers, fans, and media players.
- Existing Home Assistant filtering remains active:
  - camera/hub configuration switches without an area are excluded;
  - media players that are off remain visible with an explicit state;
  - active entities are grouped and capped for readable Telegram replies.
- The fix is implemented in the live-read routing, not by phrase matching
  the user-facing `/status` text.

## Verification

### Automated

- 269 focused NLU, agent, ChannelBridge, and route tests passed.
- Changed-Python Ruff checks passed.
- Added synthetic `/status` intent and live-bypass regression coverage.

### Live read-only REST

The exact `/status` synthetic prompt was sent to the running server and
returned live Home Assistant data:

- Climate: `סלון` — heat.
- Media: `טלוויזיה OLED77C1PVA`.
- Real switches: `פס לד`, `פס לד מזנון`.

No camera-option/configuration switches or automation records were included.

### Telegram

- Telegram polling was active with one Jarvis process.
- The channel endpoint reported `connected`.
- A real inbound `/status` message from before the fix remained in session
  history and is no longer used as evidence.
- No new real `/status` inbound update was observed after the fixed server
  restart, so live Telegram acceptance is **NOT YET VERIFIED**.

## Preserved constraints

- Model remains `qwen3.5:4b`.
- Credentials and authorization policy were unchanged.
- Home Assistant reads remained read-only.
- No Git history operation was performed.
