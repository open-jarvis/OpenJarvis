# Telegram Live E2E Preparation

**Date:** 2026-12-21
**Repository:** `/home/doron/OpenJarvis`
**Branch:** `feature/reuse-first-capability-upgrade`
**HEAD:** `b2fc53cd62426b518ea62bd5efb9c43fe1718602`
**Model:** `qwen3.5:4b`
**Status:** **BLOCKED BY APPROVAL**

## Read-Only Baseline

- Worktree: modified/uncommitted; no staged changes.
- Existing stash: one entry preserved.
- No commit, push, merge, rebase, reset, clean or production change performed.
- Ollama: reachable; `qwen3.5:4b` available.
- Production systemd unit: inactive and unit file not found.
- Existing manual application process:
  - `jarvis serve` PID `1319592`.
  - Listening on loopback port `8000`.
  - Health endpoint: `{"status":"ok"}`.
- Telegram credential key names are present:
  - `TELEGRAM_BOT_TOKEN`
  - `TELEGRAM_ALLOWED_CHAT_IDS`
  - `TELEGRAM_ALLOWED_USER_IDS`
- Both allowlist key families contain exactly one configured entry.
- No bot token, chat ID or API key value is included in this report.
- Read-only channel status:
  - channel bridge status: `connected`
  - delivered ledger rows: `35`
  - unresolved ledger rows: `0`
  - delivery failures: `0`
  - delivery unknown: `0`
  - notification rows: `3`, all sent
  - update receipts: `96`
- A durable `channel_request_jobs` table was not present in the current
  read-only sessions database snapshot.

## Poller Ownership

No second poller was started. The only live process whose command markers
match `jarvis serve` is PID `1319592`. The systemd unit is inactive, and no
additional Telegram/long-poll process was detected.

Telegram polling must not be started or restarted without explicit approval.

## Passive Sniffer

Reuse the existing privacy-safe observability surfaces:

- structured `telegram_event` logs;
- `update_id`, `correlation_id`, `chat_ref` and `requester_ref`;
- delivery ledger states;
- notification delivery ledger;
- ChannelBridge `delivery_diagnostics`;
- Telegram adapter send outcome data.

The sniffer will not record:

- Telegram bot token;
- Authorization headers;
- full private message bodies;
- full chat IDs;
- environment variable values.

It will capture UTC and monotonic timing only through read-only logging or a
separate passive JSONL writer added only after approval.

## Approved Live Plan Required

Live execution is not authorized. Before any live action, the user must approve
one scenario at a time.

| Scenario | Preconditions | Action | Expected | Evidence | Cleanup | Approval |
|----------|---------------|--------|----------|----------|---------|----------|
| A: normal | One existing poller; Ollama ready | Send one harmless text | One update; one final reply | update/correlation/ledger/message IDs; timings | None | Required |
| B: below 120s | Normal model availability | Send a short request | No progress; final below 120s | timestamps; ledger | None | Required |
| C: 120-300s | Safe operation exceeding 120s | Send approved slow request | Progress at 120s; final before 300s | progress/final IDs; timeline | Wait completion/cancel | Required |
| D: 300s timeout | Safe bounded operation | Let request reach 300s | One timeout; no late output | terminal ledger state; timing | Wait/clear test job | Required |
| E: cancel | Start slow approved request | Send `/cancel` from same chat | Cancellation only; one notice; late result dropped | cancellation Event; ledger; no late send | Wait worker exit | Required |
| F: duplicate | Safe duplicate test method | Re-deliver approved update | One execution; no duplicate | update receipts; one message | No replay cleanup | Required |
| G: delivery failure | Adapter mock preferred | Inject definite/unknown mock outcome | Definite bounded retry; unknown no blind retry | outcome/ledger/attempt count | Reset mock state | Required |
| H: restart | No active live test | Restart existing service/poller once | No replay; recovery notice/state; new request succeeds | restart timestamps; ledger; poller diagnostics | Stop/start exactly once if approved | Required separately |

## Scenario Timing

- Initial Telegram response: 120 seconds.
- Absolute continuation deadline: 300 seconds.
- Direct API generation/streaming: 300 seconds.
- Test duration:
  - A/B: under 5 minutes.
  - C: up to 5 minutes.
  - D: up to 6 minutes.
  - E: 1-3 minutes.
  - F/G: 1-5 minutes.
  - H: 5-10 minutes including restart.

## Stop Conditions

Stop live tests immediately if:

- duplicate responses appear;
- the wrong chat receives a response;
- worker/queue growth is observed;
- a deadline exceeds 300 seconds;
- Telegram conflict/poller count rises;
- Telegram or service instability appears.

## Approval Needed

No live action is authorized. Before each scenario, explicitly approve:

1. exact scenario;
2. exact service/poller to use;
3. exact test chat/request text;
4. whether restart is required;
5. whether failure/rate-limit simulation is included;
6. cleanup/rollback behavior.
