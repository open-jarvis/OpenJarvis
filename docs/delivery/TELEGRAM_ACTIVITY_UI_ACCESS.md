# Telegram Activity UI Access

## Local interface

Open this URL in a browser on the same machine as the OpenJarvis backend:

```text
http://127.0.0.1:8000/telegram
```

The page shows Telegram conversation activity with:

- Incoming messages
- Outgoing messages
- Sender/session identity
- Updated timestamps
- Pending-response status
- Auto-refresh every 5 seconds

Related local pages:

```text
http://127.0.0.1:8000/chat
http://127.0.0.1:8000/dashboard
http://127.0.0.1:8000/logs
```

## API

The UI reads:

```text
GET /v1/channels/telegram/activity?limit=50
```

Fresh verification:

- `/telegram`: HTTP 200
- `/v1/channels/telegram/activity?limit=20`: HTTP 200
- Two Telegram sessions were returned in the live session store.
- Backend Telegram tests: 46 passed.
- Frontend Vitest: 166 passed.
- Frontend production build: passed.

## Security

- The page is intended for loopback/local access.
- Shared or synthetic API-key principals are rejected.
- Keep the API key out of public chat output or source control.
- The bot token and Telegram user/chat IDs are not reproduced in this
  document or in the UI report.
