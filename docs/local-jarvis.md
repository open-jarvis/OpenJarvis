# Jarvis Local Operation

## Active layout

- API server: `127.0.0.1:8000`
- Ollama system service: `127.0.0.1:11434`
- Home Assistant: container, host networking, `127.0.0.1:8123`
- Home Assistant MCP: private local endpoint
- Default model: `qwen3.5:4b`
- Complex-model fallback: `qwen3.5:9b`
- Legacy model: `qwen2.5:3b` remains installed but is not the default
- User config: `~/.openjarvis/config.toml`
- MCP config: `~/.openjarvis/mcp-servers.json`
- HA MCP environment: `~/.openjarvis/ha-mcp.env`, mode `600`
- Memory database: `~/.openjarvis/memory.db`
- Sessions database: `~/.openjarvis/sessions.db`
- Traces database: `~/.openjarvis/traces.db`

## Model routing

- Short, ordinary, and urgent requests prefer `qwen3.5:4b`.
- Code, math, reasoning, and high-complexity requests prefer `qwen3.5:9b`.
- Ollama requests use `think=false` and a default context window of `8192`.
- The 9B model is not enabled as a permanent default.

## Benchmark result

CPU and Vulkan iGPU were tested with identical prompts and generation settings:

| Model | CPU avg TPS | Vulkan iGPU avg TPS |
|---|---:|---:|
| qwen2.5:3b | 18.01 | 14.37 |
| qwen3.5:4b | 11.27 | 9.62 |
| qwen3.5:9b | 6.35 | 4.86 |

Ollama recognizes the Intel Iris Xe through Vulkan, but CPU inference was faster
and consumed less load latency in the benchmark. Vulkan acceleration is therefore
not enabled permanently.

The optimized local runtime now disables Thinking for normal chat, uses an
8192-token context and a 256-token output cap, and keeps `qwen3.5:4b` resident
for 30 minutes after use. A warm post-optimization check averaged `12.52`
evaluation tokens/s with a measured model load time of `0.001s`.

## Home Assistant

The Home Assistant MCP server is discovered at startup and provides read/write
proxies through OpenJarvis. Every Home Assistant tool call passes one
server-side policy (`openjarvis.smart_home.policy`) inside `ToolExecutor`, so
agents, REST and MCP routes cannot bypass it. The language model never decides
what is allowed.

| Tier | Examples | Behaviour |
|---|---|---|
| T0 read | state, search, overview | immediate, any entity |
| T1 | allowlisted light/switch/climate on/off, AC temperature 18–28°C | immediate, state read back before success is claimed |
| T2 | media players, covers, fans, scenes, any non-allowlisted entity | human approval (valid 15 min) |
| T3 | locks, alarms, automations/scripts, backup/restore, deletion, config | human approval by exact id (valid 10 min) |

Approvals are human-only: `/approve <id>` / `/deny <id>` (or exactly `yes <id>`)
in the authorized Telegram chat, or the authenticated REST endpoints. A decision
must be the *whole* message: negated ("I do not approve <id>"), quoted,
interrogative or longer messages approve nothing (the bot says so and does not
forward them to the model). Approvals are bound to the requester, the action and
a SHA-256 of the exact payload, are single-use, expire, and are audited
(`approval_audit`). `yes all` approves pending T2 actions only and never T3. The
approval notice lists every pending id with the description the server-side policy
built from the validated payload (model-supplied fields are stripped of markup and
length-capped), so you see what you are approving. The
bulk decision is bound to a server-created batch ID, requester, chat, exact T2
action IDs and payload hashes. A changed, added, removed or expired action invalidates
the batch. `yes all` without a previously displayed valid T2 batch is rejected.
model cannot queue, approve or execute actions (`record_decision`,
`execute_pending_actions`, `queue_action`, `check_permission` and
`get_pending_actions` are not offered to the channel agent).

**Execution is never retried.** An approved action is leased once and ends in
exactly one terminal state: `executed` (verified), `not_executed` (proven that
nothing was dispatched), `failed` (the target reported an error) or `uncertain`
(timeout/transport error/unverified: the change may have happened). Home
Assistant cannot guarantee exactly-once execution, so a failed or uncertain
action is never put back in the queue. If a write times out, a read-back that
shows the requested state is reported as executed; otherwise the action is
`uncertain`, listed under `/pending`, and the recovery is a *new* command with a
*new* approval. A process crash mid-execution settles the abandoned lease as
`uncertain` at the next start.

**REST approvals need authentication.** Keyless local mode gives every caller the
placeholder identity `rest:local`; it may list and deny actions but can never
approve one (otherwise an unauthenticated caller could create and approve its own
privileged action). Approving over REST requires the API key from a direct
loopback request; a shared key from elsewhere cannot touch personal approvals.
A same-host reverse proxy that adds no forwarding headers and rewrites `Host` to
loopback would look direct, so do not front Jarvis with one.

T1 is limited to reversible services on allowlisted entities: light/switch
`turn_on`/`turn_off`, and climate `turn_on`/`turn_off`/`set_temperature`
(18–28 °C)/`set_hvac_mode`/`set_fan_mode`. Every climate payload that carries
`temperature`, `target_temp_low`, or `target_temp_high` is validated at 18–28 °C,
including `turn_on`, `set_hvac_mode`, and `set_fan_mode`; strings, booleans,
nulls, NaN, infinity and low > high ranges are rejected. Anything else, including an
unlisted entity, needs approval.

Natural-language device commands (Hebrew and English) are handled before the
model: on/off, "turn everything off", AC temperature, negation ("don't turn it
off"), questions versus requests, follow-ups ("turn it off" after a device was
discussed) and ambiguity (it asks which device instead of guessing). Replies are
in the language of the latest message and report one of: verified, waiting for
approval, denied by policy, timed out, unavailable, mismatch or unverified.

Group targets (`area_id`, `device_id`, `entity_id: all/list`) are rejected for
writes; services that cannot be verified (`toggle`) are not allowed.

## Utilities, timeouts and memory

- `current_datetime` and `calculator` are always available to the channel agent;
  clock and arithmetic questions are answered without a model call.
- One wall-clock budget (60 s) covers a whole message; a timeout produces a
  specific reply in the user's language instead of a generic fallback.
- Memory is explicit only: "תזכור ש…" / "remember that …", corrections,
  "תשכח ש…" / "forget …" and "מה אתה זוכר עליי?" are handled without the model and
  stored per requester in `~/.openjarvis/explicit_memory.db`. Ordinary chat is never
  stored. The automatic fact-extraction service stays disabled.

## Memory and sessions

The SQLite memory backend includes a native-Fallback implementation and works
without the optional Rust extension. Sessions use `~/.openjarvis/sessions.db`
and have a 168-hour retention setting in the active config.

## Telegram

The Telegram adapter is based on the native OpenJarvis channel implementation
and `python-telegram-bot`. The channel is not enabled until a valid bot token
and an allowed chat ID are configured.

Telegram secrets are kept outside the source tree:

- Secret file: `~/.openjarvis/telegram.env`, mode `600`
- Allowed chat ID: `[channel.telegram].allowed_chat_ids`
- Setup: `~/.openjarvis/bin/telegram_setup.py`

The setup command never writes the bot token into `config.toml` or command
history. It validates the bot, discovers or validates the chat ID, writes the
protected environment file and can restart the local service:

```bash
~/.openjarvis/bin/telegram_setup.py --restart
```

Until the setup command has been run successfully, Telegram remains disabled
and no Telegram messages are accepted. The setup is limited to private chats
for the initial integration; group and channel IDs are rejected.

### Delivery semantics

Every authorized, de-duplicated inbound update gets one row in the
`channel_delivery_ledger` table of `~/.openjarvis/sessions.db`:

`received → processing → reply_generated → send_attempted →`
`delivered | delivery_failed | delivery_unknown`
(side exits: `interrupted` after a crash, `ignored` when no reply is produced).
The ledger never stores tokens, URLs or message text, and its status output
shows only a masked chat reference and a hashed requester reference.

- `delivered`: Telegram's Bot API answered HTTP 2xx with `ok: true` for every
  chunk and returned the message ids. A generated reply is never called
  delivered without that acknowledgement.
- `delivery_failed`: Telegram definitely did not accept it (no token, recipient
  outside the allowlist, 4xx, 429 after the bounded retries, connection failed
  before anything was sent). Nothing retries it later: the reply stays in the
  session history and the failure is logged (`reply_not_delivered`).
- `delivery_unknown`: it may have been accepted (read/write timeout or reset,
  5xx at any point of a chunk, a 2xx without `ok: true`, only some chunks
  accepted). It is logged and **never re-sent automatically**.

Delivery is **not exactly-once**. Failures that prove nothing was accepted are
retried inside the adapter with a bound (429 honouring `retry_after` up to 10 s,
connect errors: twice each, with back-off). A 5xx is never retried: it is recorded
as `delivery_unknown` because Telegram may already have processed the request.
A Markdown parse error is re-posted
once as plain text. Queued notifications (restart notices, proactive alerts) are
retried at most three times after a definite failure; an ambiguous outcome retires
the row instead of repeating it, and drains are serialized so one row is never
sent by two threads at once.

Crash recovery runs in the background right after the channels connect (at most
50 rows, 5 re-sends and 20 s), so a slow network can never hold up startup. An
update that was `received`/`processing` gets one short "I restarted, please
resend" notice (deduplicated, authorized chat only); a reply that was generated
but never sent is re-sent once from the stored history; a send that was in flight
becomes `delivery_unknown` and is never re-sent. Inbound messages are never
replayed. Known gap: an update still waiting for the per-chat lock when the
process dies has no ledger row yet and is lost silently.

A second poller (HTTP 409 Conflict) is logged without the token
(`stage=poll_conflict`, and `poll_conflict_persistent` after five in a row);
python-telegram-bot's own back-off (capped at 30 s) keeps retrying, so no restart
loop is created. `GET /v1/channels/status` reports the ledger counts and polling
health under `delivery`.

## WhatsApp

The OpenJarvis WhatsApp channel is intentionally disabled until the user selects
one of:

- WhatsApp Cloud API
- an approved third-party integration
- a personal-account Baileys setup

Baileys or a personal account must not be enabled without an explicit user
decision and sender allowlist.

The existing Home Assistant `pingwa` integration remains unchanged.

## Remote access

- Tailscale is active.
- Tailscale Serve exposes Home Assistant only within the tailnet.
- Ollama remains bound to `127.0.0.1`.
- Jarvis remains bound to `127.0.0.1:8000` until HTTPS/Tailscale is available.
- SSH remains available.
- No Funnel or public Internet route is configured for Ollama or Jarvis.
- The HTTP listener serves plain HTTP on loopback. Prefer Tailscale HTTPS for
  API-key transport and do not use this URL on an untrusted network.

## API authentication

The Jarvis API is protected by `OPENJARVIS_API_KEY` or `[server.auth].api_key`.
The active key is resolved in this order: explicit CLI/startup argument,
`OPENJARVIS_API_KEY`, then `[server.auth].api_key` in
`~/.openjarvis/config.toml`. The config-key field is now part of `ServerConfig`,
so `jarvis serve` and factory-created app instances resolve TOML keys consistently.
The config file is kept with mode `600`.
`/health` remains available without credentials; `/v1/*`, `/api/*`, metrics,
and API documentation require `Authorization: Bearer <key>` while a key exists.

Any Home Assistant `rest_command` that calls Jarvis must add the same
authorization secret and use `qwen3.5:4b` for normal chat calls. Restoring a
pre-API-key `rest_command` configuration will return HTTP 401 from Jarvis.

Key creation and revocation are written to the config file in 0600 mode.
Changing or revoking a key requires restarting the running service before the
old key stops being accepted. `jarvis auth revoke-key` makes this limitation explicit:
it does not claim that an already-running process has immediately invalidated
the key. Browser chat, the savings dashboard, local scripts,
the OpenAI-compatible client, Home Assistant `rest_command`, and managed-agent
clients must use the new key after a restart. `/health` remains a liveness-only
endpoint.

When no key is configured, loopback deployments keep the existing keyless
`rest:local` convenience mode. REST approval is still fail-closed: without an
authenticated API key `/v1/approvals/*/approve` always answers 403. Direct
loopback callers with a valid key use the `rest:local` principal; forwarded or
shared-key callers remain shared principals and cannot approve personal actions.

## Browser chat interface

Open the local chat interface in a browser:

- `http://127.0.0.1:8000/`
- `http://127.0.0.1:8000/chat`

The first `/health` page is not the chat UI. Paste the `server.auth.api_key`
value from `~/.openjarvis/config.toml` into the **Jarvis API key** field in the
chat page and save it. The browser stores the key only in its own localStorage.

The savings dashboard is at `http://127.0.0.1:8000/dashboard`. It links back
to the chat page and uses the saved API key for authenticated `/v1/savings`
requests.

## Recovery

The implementation backup is in:

`~/.copilot/session-state/303a3212-a246-4130-9320-24c779f290ba/files/pre-implementation-backup/`

Restore the active config:

```bash
cp -p pre-implementation-backup/openjarvis-user/config.toml ~/.openjarvis/config.toml
systemctl --user daemon-reload
systemctl --user restart openjarvis-local.service
```

Restore the user service unit:

```bash
cp -p pre-implementation-backup/systemd-user/openjarvis-local.service \
  ~/.config/systemd/user/openjarvis-local.service
systemctl --user daemon-reload
systemctl --user restart openjarvis-local.service
```

Restore project tracked changes:

```bash
cd /home/doron/OpenJarvis
git apply --reverse pre-implementation-backup/tracked.diff
tar -xzf pre-implementation-backup/untracked.tar.gz
```
