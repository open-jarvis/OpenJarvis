# OpenJarvis User Action Checklist

Only actions requiring the user's input or permission are listed here.

## Completed and freshly verified

- [x] OpenJarvis service is active on `127.0.0.1:8000`.
- [x] Ollama is active and `qwen3.5:4b` is available.
- [x] `/health`, `/ready`, `/v1/ready`, `/v1/models` and chat routes are
  verified.
- [x] Chat completed with `operational-ready`.
- [x] Loopback REST Chat identity and shared-key fail-close are implemented
  and unit-tested.
- [x] Changed-Python Ruff check passed.
- [x] 931 targeted backend/Telegram/identity tests passed.
- [x] Telegram bot identity `DoronHA_bot` passed `getMe`.
- [x] Existing Telegram bot token and allowed chat ID are present.
- [x] Numeric Telegram user ID was added to `TELEGRAM_ALLOWED_USER_IDS`
  and loaded by the restarted process.
- [x] Live English outbound Telegram send returned `sent`.
- [x] Live Hebrew outbound Telegram send returned `sent`.
- [x] Authorized incoming user turn and assistant response turn were observed
  in the Telegram session store.
- [ ] Live notification queue delivery remains unconfirmed.
- [x] No commit, push, merge or rebase was performed.

## 1. Telegram Live status

- [x] Telegram private-chat sender ID is configured and loaded.
- [ ] Live notification queue delivery.
- [ ] Live duplicate-update test.
- [ ] Live group/supergroup round trip.

Current local state:

- Token present: yes.
- Allowed chat ID present: yes.
- Allowed user ID count: one.

## 2. Authorized Telegram Live test

- [ ] Send one harmless private Hebrew message.
- [ ] Send one harmless follow-up for multi-turn context.
- [ ] Send one harmless private English message.
- [ ] Verify outbound response routing and chat identity separation.
- [ ] Verify one harmless notification queue delivery.
- [ ] Verify duplicate update handling.
- [ ] Reject an unauthorized sender in a controlled test.

Do not claim Telegram Live success until an actual live round trip is
completed.

## 3. API authentication

- [x] Loopback direct requests use the existing trusted `rest:local` identity.
- [x] Remote/shared API-key principals remain fail-closed.
- [ ] Configure a real per-user authentication integration if personal REST
  Chat identities are required outside loopback.
- [ ] Keep the API key out of source control and public chat output.

## 4. External integrations

- [ ] Home Assistant reversible live write/readback.
- [ ] WhatsApp live credentials and authorized message.
- [ ] iMessage/macOS/BlueBubbles setup.
- [ ] Google Calendar OAuth and explicit read/write test.
- [ ] Slack live setup (outside the current stabilization scope).

No live write or live send was performed for these integrations.
