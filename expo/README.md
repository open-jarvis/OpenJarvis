# OpenJarvis Android (Expo)

A separate Expo / React Native Android client inside the existing OpenJarvis repository. The original Tauri desktop project remains in its existing folders.

## Current scaffold

- Native React Native app shell and chat UI.
- Expo SecureStore integration for on-device API key storage.
- EAS build profiles configured for APK builds.

## Not implemented yet

This is a starter scaffold, not a completed Jarvis assistant. It does not yet connect to the OpenJarvis Python backend, OpenAI/Gemini, local Qwen, speech recognition, the Hey Jarvis wake word, background listening, or Android phone actions. Those need further integration and native Android work. No APK has been built or tested yet.

## Requirements

Node.js 22.13+ and an Expo account for EAS cloud builds.

## Run

```bash
cd expo
npm install
npx expo start
```

## Build APK

```bash
npx eas-cli@latest login
npx eas-cli@latest build --platform android --profile preview
```

The EAS build will provide an APK link after it completes.
