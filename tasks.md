# React Native iOS Client Architecture – Implementation Tasks

- [x] **Backend Setup**
  - [x] Install Tailscale on Mac mini and verify connectivity (`100.67.169.45`).
  - [x] Deploy OpenJarvis/Ollama API on Mac mini (expose `/v1/models` and `/v1/chat/completions`).
  - [x] Verify API works locally and over Tailscale via curl.
  - [ ] Configure Cloudflare Tunnel (`cloudflared tunnel run ai-gateway`) *(Deferred to Phase 2)*.
  - [ ] Add optional Bearer token auth to the Cloudflare endpoint *(Deferred to Phase 2)*.

- [x] **Frontend Scaffold**
  - [x] Initialize Expo project (`mobile-ai-client`).
  - [x] Configure TypeScript, Expo Router (`app/_layout.tsx`, `app/(tabs)/_layout.tsx`).
  - [x] Setup Tab and History navigation for multi‑chat management.
  - [x] Implement Settings screen (server URL, API key, model selector, latency test).

- [x] **Chat Engine & UI**
  - [x] Add SSE streaming client with chunk processing and reasoning/thinking support.
  - [x] Create markdown‑enabled chat bubble component with code syntax styling (`react-native-markdown-display`).
  - [x] Add copy-to-clipboard (`expo-clipboard`), regenerate last response, and haptic feedback (`expo-haptics`).
  - [x] Add interactive Model Quick-Picker bottom sheet in the chat header.
  - [x] Implement sliding context window (last 15 messages + system prompt).
  - [x] Show connection status badge (Connected / ms latency / Offline) and model pill.

- [x] **Multi‑Chat Persistence**
  - [x] Implement local storage schema via `@react-native-async-storage/async-storage` (v2.2.0 + memory fallback).
  - [x] Implement auto‑titling of new chats from first user message.
  - [x] Add History screen for conversation list (switch, create new, search, rename, delete, clear all).

- [x] **Settings & Auth**
  - [x] Endpoint presets (Tailscale Mac mini / Localhost), dynamic `/v1/models` picker, and latency test.
  - [x] Temperature presets, system prompt, and sliding context window configuration.
  - [x] Bearer Token and Cloudflare Zero Trust Service Token (`CF-Access-Client-Id` / `CF-Access-Client-Secret`) support.

- [x] **OpenJarvis Clone Features (Tools, Approvals, Live Web & Telemetry)**
  - [x] Auto-detect **OpenJarvis Server** (`/v1/info`) vs **Raw Ollama** in header badge & Jarvis Hub.
  - [x] Add **Jarvis Hub** tab (`app/(tabs)/jarvis.tsx`) with runtime status, `/v1/savings` telemetry, 37-module toolkit catalog, and quick-try prompts.
  - [x] Add **Tool Approvals UI** (`/v1/approvals/pending`, Approve/Deny buttons, tab badge count).
  - [x] Add **Tool Execution Cards** (`ToolCallsList` parsing `delta.tool_calls` in SSE streams).
  - [x] Add **Real-Time Date Injection & Web Search Toggle** (`🌐 Web` in Chat + DuckDuckGo/Tavily fallback for raw Ollama + OpenJarvis `:8000` preset in Settings).
  - [x] Add **Thinking Mode (Qwen 3.5)** selector (`Off (Fast)` default for ~0.4s replies, `Low`, `Deep`).

- [x] **EAS & Documentation**
  - [x] Add `eas.json` with development, preview, and production channels.
  - [x] Write `mobile-ai-client/README.md` with Phase 1 (Tailscale), Phase 2 (Cloudflare), and Friend Onboarding guide.

- [x] **Styling & Libraries**
  - [x] Dark mode theme (#0d1117 / #161b22) matching Apple Silicon Jarvis UI.
  - [x] Native vector icons (`@expo/vector-icons/Ionicons`).
  - [x] Safe area insets handling (`react-native-safe-area-context`).

- [x] **CLI Testing & Verification**
  - [x] TypeScript typechecking verified clean (`npx tsc --noEmit`).
  - [x] Native iOS bundling verified clean (`npx expo export --platform ios`).
  - [x] API endpoint verified via CLI (`GET /v1/models` and `POST /v1/chat/completions` on `http://100.67.169.45:11434`).

- [ ] **Pending / Remaining Tasks (iOS & Friend Sharing)**
  - [ ] **Verify AsyncStorage persistence in Expo Go on iOS**:
    - *Context*: Previously hit `AsyncStorageError: Native module is null, cannot access legacy storage`.
    - *Fix applied*: Downgraded `@react-native-async-storage/async-storage` from `3.1.1` to SDK 58 compatible `2.2.0` and added in-memory fallback in `src/storage.ts`. Needs live verification on iPhone.
  - [x] **Request Timing & Telemetry**:
    - Tracked time-to-first-token (TTFT) and total request duration in `src/api.ts` (`RequestMetrics`).
    - Added live elapsed timer while streaming and persisted completion time badge (`1.8s · first token 0.4s`) on assistant bubbles in `app/(tabs)/index.tsx`.

- [ ] **Friend Onboarding & Public Access (iOS via Expo Go)** *(Phase 2)*
  - [ ] **Expose Mac mini over HTTPS** (Cloudflare Tunnel `cloudflared` + optional Bearer token auth, since friends aren't on your Tailnet and iOS ATS requires HTTPS for non-local traffic).
  - [ ] **Configure EAS Project (`eas.json`) & Expo Cloud (`eas init`)**.
  - [ ] **Invite friends’ Expo accounts** to the Expo project team so the app appears in their **Expo Go** on iPhone.
  - [ ] **Configure OTA Updates (`eas update`)** so UI/code changes push automatically to friends.
  - [ ] **Write short onboarding guide** (install Expo Go, accept invite, launch app).
