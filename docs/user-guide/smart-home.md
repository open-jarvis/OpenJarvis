# Smart Home Assistant

The `smart-home` preset turns OpenJarvis into a Hebrew smart-home assistant
connected to Home Assistant through MCP and to WhatsApp through either Baileys
or WhatsApp Cloud API.

## Install

```bash
jarvis init --preset smart-home --force
ollama serve
ollama pull qwen3.5:4b
ollama pull qwen3.5:9b
jarvis serve
```

The preset enables an orchestrator agent, SQLite sessions, local memory,
Home Assistant MCP, and WhatsApp. It does not create or change Home Assistant
devices or automations.

For this host, `qwen3.5:4b` is the fast default and `qwen3.5:9b` is selected
for complex, code, math, and reasoning requests. Intel Vulkan acceleration is
optional; CPU was faster in the benchmark and is the supported default.

## Home Assistant MCP

Create `~/.openjarvis/ha-mcp.env`:

```bash
chmod 600 ~/.openjarvis/ha-mcp.env
```

```dotenv
HA_MCP_URL=https://ha.example.com/private-mcp-endpoint
```

The URL must be the Streamable HTTP endpoint exposed by your Home Assistant MCP
server. Keep the endpoint private and do not commit it to source control.

## WhatsApp authorization

Set one or more authorized phone numbers or WhatsApp JIDs in the environment:

```bash
export WHATSAPP_ALLOWED_SENDERS="972501234567,972509876543"
```

The preset requires authorization and fails closed while the allowlist is empty.
Digits, leading `+`, and `@s.whatsapp.net` JIDs are normalized for matching.

Baileys is the default. On first startup it prints a QR code. Scan it with the
WhatsApp account that should receive assistant replies.

To use WhatsApp Cloud API, set:

```bash
export WHATSAPP_ACCESS_TOKEN="..."
export WHATSAPP_PHONE_NUMBER_ID="..."
export WHATSAPP_VERIFY_TOKEN="..."
export WHATSAPP_APP_SECRET="..."
```

Then switch the preset:

```toml
[channel]
enabled = true
default_channel = "whatsapp"
```

Configure the Meta webhook to use:

```text
GET/POST https://your-openjarvis-host/webhooks/whatsapp
```

The `hub.verify_token` value must match `WHATSAPP_VERIFY_TOKEN`. Meta webhook
payload signatures are verified with `WHATSAPP_APP_SECRET`.

## Sensitive Home Assistant actions

Read-only status checks and ordinary explicit device commands can run normally.
Locking, security alarms, backup/restore, deletion, and automation changes require
approval. The assistant queues these actions and sends a 12-character action ID.

Approve or deny by replying:

```text
<action-id> כן
<action-id> לא
```

English `yes`/`no`, `approve`/`deny`, and `always` syntax are also supported by
the approval parser. Sensitive `high` actions are never auto-approved or
remembered.

## Proactive Home Assistant alerts

Set a shared webhook secret and the WhatsApp recipient:

```bash
export HOMEASSISTANT_WEBHOOK_SECRET="random-long-secret"
export HOMEASSISTANT_WHATSAPP_RECIPIENT="972501234567"
export HOMEASSISTANT_ALLOWED_EVENTS="leak_detected,smoke_detected,door_open,temperature_alert"
```

In Home Assistant, send a POST request to:

```text
https://your-openjarvis-host/webhooks/homeassistant
```

Include the shared secret in one of these headers:

```text
X-OpenJarvis-HomeAssistant-Secret: random-long-secret
X-Home-Assistant-Token: random-long-secret
Authorization: Bearer random-long-secret
```

Example JSON payload:

```json
{
  "event_type": "leak_detected",
  "title": "Leak detected",
  "confirmed": true,
  "area": "Kitchen",
  "timestamp": "2026-12-12T22:30:00+02:00",
  "meaning": "Water may be leaking",
  "recommendation": "Check the kitchen and shut off the water if confirmed"
}
```

The webhook distinguishes confirmed and suspected events, but only sends fields
present in the payload. It does not invent a location, time, cause, or
recommended action.
