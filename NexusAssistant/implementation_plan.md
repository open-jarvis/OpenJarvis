# Nexus implementation plan

Living roadmap for the Nexus iOS app. Update the status markers and the log at the bottom whenever work lands.

**Constraints:** local AI only (Ollama on ai-nuc, no paid APIs); always-dark Catppuccin UI; approval before any agent takes external action.

Status key: `[x]` done and verified, `[~]` built but not yet verified on a real iPhone, `[ ]` not started.

---

## Phase 1: Core chat (v1.0)

- [x] Ollama client: streaming `/api/chat`, model list, version check, friendly Tailscale errors
- [x] Conversations persisted with SwiftData, auto titles, pinning, model picker per chat
- [x] Markdown rendering and photo attachments
- [x] Catppuccin Mocha / Macchiato / Frappé, always dark
- [x] ATS fix for plain-HTTP Tailscale IPs (`NSAllowsArbitraryLoads` only)

## Phase 2: Voice, tasks, Siri (v1.1)

- [~] Conversation mode: unlimited length, configurable silence timeout, barge-in, exit phrases
- [~] "Hey Nexus" wake phrase (foreground and background audio)
- [~] Siri Shortcuts: Talk to Nexus, Ask Nexus, Add a task in Nexus
- [x] Tasks with due-date reminders and tool calling (verified: "Buy milk tomorrow 9am")
- [x] Memory with tool calling

## Phase 3: Abilities (v1.2)

- [x] Web search via SearXNG on ai-nuc `:8888`, DuckDuckGo fallback, page reader with price detection (verified: PS5 Pro price)
- [x] Location: current place, nearby search, directions, weather via Open-Meteo (verified in simulator)
- [~] Calendar read/create, calculator, past-chat search
- [x] Explicit "remember that..." capture plus optional automatic memory learning (verified)
- [~] Skills with five built-ins and Claude `SKILL.md` import
- [~] Plugins: MCP Streamable HTTP client with timeouts and failure caching
- [x] Claude export import: zip reader, conversations, memories, projects (verified with a sample export)
- [x] Default model moved to `qwen3.5:9b` (tools + vision + thinking); thinking off by default for speed

## Phase 4: Voice quality and polish (v1.2, build 3)

- [x] Kokoro neural TTS on ai-nuc `:8880` (CPU) via `server/kokoro/docker-compose.yml` (verified: bm_george, bm_lewis, bm_fable)
- [~] Sentence-streamed speech with prefetch, server voice picker, iPhone voice quality labels
- [x] Settings gear on the chat screen, `nexus://settings` deep link
- [~] Photos in conversation mode (camera and library), vision capability check (model vision verified via API)
- [x] Markdown: tables, task lists, links, strikethrough, code blocks with highlighting and Copy (verified in simulator)

## Phase 5: Buzz agent swarm integration (next)

Depends on the swarm plan in `office-plan`: `docs/infrastructure/stacks/buzz/implementation_plan.md`.

- [ ] MCP server on Tailscale that wraps `buzz-cli` (`start_project`, `project_status`, `list_overnight_results`)
- [ ] Add it in Nexus: Settings > Plugins
- [ ] Built-in skill "project-starter": turn a spoken idea into a project brief and post it to Buzz for the chief-of-staff agent
- [ ] Morning briefing includes overnight agent results (extend the `daily-briefing` skill)
- [ ] Push or ntfy notification only when an agent posts a plan that needs approval; everything else goes into the morning digest (Notification policy)

## Phase 5b: Neurodivergent support (v1.3)

Built for time blindness, hyperfocus and forgetting body needs. Gentle, non-judgmental copy.

- [~] Care log (water, food, bathroom, break, meds); one combined maintenance nudge (see Notification policy), Done / Later (1h) actions
- [~] Focus sessions with time budgets: one alert at the planned end (Extend 15 / Stop), optional single follow-up; no progress pings
- [~] Optional time chimes ("It's 2:30."), default every 60 min, dropped when they would crowd another notification
- [~] Today screen (sun icon): clock, day-left bar, focus ring, care grid, minutes per subject, dashboard summary, Brief me
- [~] Assistant tools (log_care, get_care_status, start_focus, stop_focus, get_focus_status) and a wellbeing line in the system prompt when care is overdue
- [~] Siri: "Log water in Nexus", "Start focus in Nexus"
- [x] Care and focus sync to the command center (`https://netcup-gateway.taild5c0d3.ts.net`, Tailscale only); verified POST /api/care
- [ ] Live Activity / Dynamic Island focus timer (needs a Widget Extension target added in Xcode)
- [ ] Raspberry Pi wall screen (`office-plan/docs/infrastructure/stacks/command-center/raspberry-pi-wall.md`)

## Notification policy (v1.3, 2026-12-03)

Added after Dec 1, when six self-care alerts arrived back to back (one per care type, all firing a minute after launch). These rules apply to everything Nexus, the command center and Buzz send to Bryan's phone.

1. **One self-care nudge.** Water, food, bathroom and breaks are combined into a single "Maintenance check", about every 3 hours (adjustable 1.5 to 6 h). It lists only the items past their due time. Logging any item pushes the next one back. The first nudge after install waits at least 20 minutes. Meds are not interval nudges; use a task at fixed times.
2. **Tone.** Operational maintenance, gentle, never nagging: "Routine maintenance window: fluids and fuel. Top up whatever is low at your next natural pause." No guilt, no minutes overdue, no "still".
3. **Results only.** No progress or "still working" pings (the 50% and 90% focus check-ins and the 15-minute overrun chain were removed). Send a notification only for a result or something that needs Bryan.
4. **Low total, batched.** `NotificationGate` (`Support/NotificationGate.swift`) schedules everything:
   - *needsYou* (task reminders, focus end): always delivered, silently during quiet hours.
   - *deferrable* (care nudge, focus follow-up): moved to keep a minimum gap (default 45 min) from any other notification, skipped once the daily limit (default 6) is reached.
   - *ambient* (time chimes): dropped if they would crowd anything else; never count toward the limit.
   A ledger in UserDefaults remembers what was scheduled so reopening the app never triggers a new burst.
5. **Quiet hours and tuning.** Nothing buzzes during quiet hours. Settings > Notifications tunes nudge spacing, sound (off by default), per-item due times, daily limit, minimum spacing, quiet hours, focus alerts and time chimes, and shows when the next nudge is due.

Future senders (Buzz overnight results, command center alerts) must follow the same rules: one morning digest for anything that can wait, an immediate push only when an approval is blocking work.

- [~] NotificationGate with priorities, ledger, daily limit, minimum gap, quiet hours
- [~] Combined maintenance nudge replaces per-type care reminders (legacy pending ones are cancelled on upgrade)
- [~] Settings > Notifications page
- [ ] Unit tests for `NotificationGate.plan` (gap, quiet hours, daily limit)

## Phase 6: Hardening

- [ ] Real-device test pass: conversation mode, barge-in, wake word, Siri, camera, library picker, Kokoro
- [ ] Unit tests: Markdown parser, Claude import parser, MCP SSE parsing, date parsing
- [ ] UI test runner on a physical device (the Xcode 27 simulator runner hangs)
- [ ] TestFlight build with a unique App Store name
- [ ] Move deprecated MapKit/CoreLocation calls (`placemark`, `CLGeocoder`) to the iOS 26+ APIs

## Known issues

- The UI test runner hangs on the Xcode 27 simulator; tests were done with a CLI harness and simulator screenshots.
- Xcode's local-only inner repository (`NexusAI/.git`, one auto commit) was moved to `~/code/llc/nexus/NexusAI-inner-git-backup` on 2026-11-29 so the app files could be tracked here. This repository is the source of truth.

## Log

- 2026-12-03: Notification throttling. Combined maintenance nudge, NotificationGate (daily limit, minimum gap, quiet hours), progress pings removed, Settings > Notifications. Installed on the iPhone.

- 2026-11-30: v1.3 work. MCP hub import and URL validation; ND support (care, focus, chimes, Today, Siri); command center dashboard live on netcup.

- 2026-11-29: v1.2 (build 3). Abilities, skills, plugins, Claude import, Kokoro voice, streamed speech, Markdown/code rendering, photos in conversation mode, Settings gear. Repository documented and committed in grouped commits.
