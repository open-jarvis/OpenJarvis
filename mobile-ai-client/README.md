# OpenJarvis Mobile AI Client

Native React Native (Expo) iOS chat client connecting to your Mac mini's local OpenJarvis / Ollama inference server.

## Features
- **Real-Time SSE Streaming**: Streams OpenAI-compatible `/v1/chat/completions` chunks with support for reasoning/thinking blocks (`qwen3.5:9b`) and live elapsed timers.
- **Request Telemetry**: Tracks and displays Time-To-First-Token (TTFT) and total completion duration on every response.
- **Model Quick-Picker**: Switch models (`qwen3.5:9b`, `qwen2.5:14b`, etc.) directly from the chat header.
- **Multi-Chat Persistence**: Local conversation history with auto-titling, search, rename, delete, and sliding context window (configurable, default 15 turns).
- **Markdown & Clipboard**: Syntax-styled code blocks, copy-to-clipboard, regenerate response, and native iOS haptics.
- **Flexible Auth**: Supports Bearer tokens and Cloudflare Zero Trust Service Tokens (`CF-Access-Client-Id` / `CF-Access-Client-Secret`).

## Quick Start (Phase 1: Private Tailscale)

1. Ensure Ollama / OpenJarvis is running on your Mac mini and reachable over Tailscale (`http://100.67.169.45:11434`).
2. Ensure your iPhone is on the same Tailscale network and has **Expo Go** installed.
3. Start the dev server:
   ```bash
   cd mobile-ai-client
   npx expo start --clear
   ```
4. Scan the QR code with Expo Go on your iPhone.

## Sharing with Friends (Phase 2: Cloudflare Tunnel + Expo Go)

1. Expose your Mac mini API over HTTPS via Cloudflare Tunnel:
   ```bash
   cloudflared tunnel run ai-gateway
   ```
2. Link the project to Expo Cloud (`eas init`) and publish an update (`eas update --branch preview`).
3. Invite your friends' Expo accounts on [expo.dev](https://expo.dev).
4. **Friend Onboarding**:
   - Install **Expo Go** from the iOS App Store.
   - Sign in with the invited Expo account.
   - Open `mobile-ai-client` from the Expo Go home screen.
   - In **Settings**, enter the Cloudflare HTTPS URL (and optional API key / CF Access tokens) and tap **Test Server Connection**.
