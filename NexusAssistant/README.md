# Nexus

A personal AI assistant for iPhone that talks to **your own Ollama server over Tailscale**. It works like the Claude mobile app, but every model runs on hardware you own, so there are no API bills.

Always dark, themed with Catppuccin (Mocha, Macchiato, Frappé).

## What it does

| Area | Features |
|------|----------|
| Chat | Streaming replies, Markdown (tables, task lists, links), syntax-highlighted code blocks with Copy, photo attachments (camera or library), model picker, conversation history, auto titles |
| Conversation mode | Hands-free voice with no time limit, configurable silence timeout, sentence-by-sentence speech while the reply streams, tap to interrupt, photos mid-conversation |
| Voices | iPhone voices (Premium/Enhanced picked automatically) or neural voices from a Kokoro server (`server/kokoro`) |
| "Hey Nexus" | Wake phrase while the app is open or listening in the background; Siri Shortcuts ("Talk to Nexus", "Ask Nexus", "Add a task in Nexus") otherwise |
| Abilities (tools) | Web search (SearXNG, DuckDuckGo fallback) and page reading, nearby places, directions, weather, tasks with reminders, calendar, memory, calculator, past-chat search |
| Memory | "Remember that..." saves instantly; optional automatic learning from conversations |
| Skills | Reusable instructions the model loads on demand; imports Claude `SKILL.md` files; five built in |
| Plugins | Any MCP server (Streamable HTTP) reachable from the phone, e.g. over Tailscale |
| Wellbeing | Care log, focus blocks, Today screen; one gentle combined "maintenance" nudge every few hours, a daily notification limit, minimum spacing and quiet hours (Settings > Notifications) |
| Import | Claude data export (.zip): conversations, memories, projects as skills, plus "learn about me" memory extraction |

## Requirements

- iPhone on iOS 27 or later, Xcode 27
- An Ollama server reachable from the phone (Tailscale recommended). Tool use needs a tool-capable model; the app defaults to `qwen3.5:9b`
- Optional: SearXNG with the JSON format enabled (web search), Kokoro TTS (`server/kokoro`)

## Run it

1. Open `NexusAI/NexusAI.xcodeproj` in Xcode.
2. Select your iPhone and press Run (Cmd+R).
3. In the app: gear icon > Server, enter your Ollama URL (default `http://100.73.71.29:11434`) and tap Test.

For TestFlight: Product > Archive > Distribute App. Use a unique App Store name (for example "Nexus - Local AI"); the home-screen name stays "Nexus".

## Repository layout

```
NexusAI/                 the app (SwiftUI, SwiftData)
  NexusAI/
    Services/            Ollama client (streaming, tools, thinking control)
    ViewModels/          chat loop, tool loop, memory capture
    Tools/ Skills/ Plugins/   abilities exposed to the model
    Voice/               speech recognition, TTS queue, conversation mode
    Import/              Claude export reader (zip + JSON)
    Intents/             Siri / Shortcuts
    Views/ Theme/        UI and Catppuccin palette
  docs/                  design notes (DESIGN.md, DESIGN-v2.md)
server/kokoro/           docker compose for the neural voice server
implementation_plan.md   roadmap and status
NexusAssistant/          first prototype (kept for history, not built)
```

## Privacy

Chats, memories, tasks and imported history are stored on the device (SwiftData). Requests go only to servers you configure (Ollama, SearXNG, Kokoro, MCP plugins), plus Apple Maps and Open-Meteo for location and weather tools.
