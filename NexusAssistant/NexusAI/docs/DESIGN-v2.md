# NexusAI v2 — Voice, Tools (Tasks/Memory), Siri

Read `docs/DESIGN.md` first (v1 conventions still apply: iOS 27, Swift 5 mode, `SWIFT_DEFAULT_ACTOR_ISOLATION = MainActor`,
file-system synchronized group — just add `.swift` files under `NexusAI/NexusAI/`; never edit `project.pbxproj` or `Config/Info.plist`;
Catppuccin colors via `@Environment(\.palette)`; settings via `@Environment(AppSettings.self)` / `AppSettings.shared`).

## Already implemented by the orchestrator (do not rewrite; use as-is)
- `Models/TaskItem.swift` — `@Model TaskItem { id, title, notes, dueDate: Date?, isCompleted, completedAt: Date?, priority: TaskPriority (.low/.normal/.high), createdAt, notificationID: String? ; init(title:notes:dueDate:priority:) }`
- `Models/MemoryItem.swift` — `@Model MemoryItem { id, content, createdAt; init(content:) }`
- `Models/Message.swift` — `MessageRole` now has `.tool`; `Message.toolActivity: [String]` (human-readable tool log shown under an assistant reply).
- `Persistence/AppModelContainer.swift` — `AppModelContainer.shared: ModelContainer` (Conversation, Message, TaskItem, MemoryItem). Use `AppModelContainer.shared.mainContext` when outside SwiftUI.
- `Navigation/AppRouter.swift` — `@Observable AppRouter.shared` with `pendingAction: AppAction?` (`.newChat/.startVoice/.openTasks/.openMemory`) and `handle(url:)` for `nexus://voice|tasks|memory`.
- `Settings/AppSettings.swift` new properties: `silenceTimeout: Double` (default 1.5 s), `speakResponses: Bool`, `voiceIdentifier: String` (empty = default), `speechRate: Double` (0.52), `wakeWordEnabled: Bool`, `wakePhrase: String` ("hey nexus"), `toolsEnabled: Bool`.
- Info.plist: microphone + speech-recognition usage strings, `UIBackgroundModes = [audio]`, URL scheme `nexus`.
- The orchestrator will wire everything into `RootView`, `ChatView`, `ConversationListView`, `SettingsView`, `NexusAIApp` AFTER you finish. Do not edit those files.

## Cross-task interface (MUST match exactly)
`ChatViewModel` (owned by Tools task) gains:
```swift
/// Sends `text` like `send(text:images:)` and suspends until the assistant reply is finished (tools included).
/// Returns the final assistant text, or nil on error/cancel. Safe to call from voice mode and App Intents.
func sendAndWait(text: String, images: [Data] = []) async -> String?
```
Existing API stays source-compatible: `init(conversation:context:settings:)`, `conversation`, `isStreaming`, `streamingText`,
`errorMessage`, `send(text:images:)`, `stop()`, `regenerate()`, `delete(_:)`.

---

## Task A — Voice (files: `Voice/SpeechRecognizer.swift`, `Voice/SpeechSpeaker.swift`, `Voice/WakeWordListener.swift`, `Voice/VoiceModeView.swift`, `Voice/VoiceSettingsSection.swift`)

### `SpeechRecognizer` (`@Observable final class`)
- Uses `SFSpeechRecognizer` + `AVAudioEngine` input tap + `SFSpeechAudioBufferRecognitionRequest` with `shouldReportPartialResults = true`,
  `requiresOnDeviceRecognition = true` when `supportsOnDeviceRecognition` (on-device has no 1-minute cap), `addsPunctuation = true`.
- **No session length limit**: the engine keeps running; each utterance gets its own recognition request. If a task ends/errs
  unexpectedly (including the server-side ~1 min limit), keep the accumulated text and transparently start a new request.
- `var transcript: String` (live, committed + partial), `var isListening: Bool`, `var audioLevel: Float` (0…1 RMS for the orb), `var error: String?`.
- `static func requestAuthorization() async -> Bool` (speech + `AVAudioApplication.requestRecordPermission`).
- `func start(onUtterance: @escaping (String) -> Void) throws` — after speech is detected, when no new words arrive for
  `AppSettings.shared.silenceTimeout` seconds, call `onUtterance(finalText)` and reset the transcript for the next utterance (keep listening).
- `func pause()` / `func resume()` (used while the assistant speaks so it doesn't hear itself), `func stop()`.
- Audio session: `.playAndRecord`, mode `.voiceChat` (echo cancellation), options `[.defaultToSpeaker, .allowBluetoothHFP, .duckOthers]`.

### `SpeechSpeaker` (`@Observable final class`, `AVSpeechSynthesizerDelegate`)
- `var isSpeaking: Bool`; `func speak(_ text: String) async` (returns when finished or stopped); `func stop()`.
- Strip Markdown before speaking (code fences → "code block omitted", `**`, `#`, backticks, list markers, links → link text).
- Voice: `AppSettings.voiceIdentifier` or best available (prefer `.premium`/`.enhanced` quality) for current language; rate `speechRate`.
- `static func availableVoices() -> [AVSpeechSynthesisVoice]` for the current language, sorted by quality then name.

### `WakeWordListener` (`@Observable final class`, `static let shared`)
- When `AppSettings.wakeWordEnabled`, continuously transcribe on-device (restarting requests every ~50 s and on error) and fire when the
  normalized transcript contains `wakePhrase` (case/punctuation-insensitive; also accept "hey nexis", "hey lexus", "a nexus" fuzzy variants).
- On detection: haptic, set `AppRouter.shared.pendingAction = .startVoice`, stop itself (voice mode owns the mic); `resumeIfEnabled()` restarts it.
- `func start()`, `func stop()`, `func resumeIfEnabled()`, `var isListening: Bool`. Must never run concurrently with `VoiceModeView`'s recognizer.

### `VoiceModeView` (full-screen cover)
```swift
struct VoiceModeView: View {
    init(viewModel: ChatViewModel, onClose: @escaping () -> Void)
}
```
- Claude-voice-mode feel: `palette.crust` background, large animated orb in the center (gradient `mauve`→`peach`→`pink`) that scales with
  `audioLevel` while listening, pulses while thinking, and ripples while speaking. Status text: "Listening…", "Thinking…", "Speaking…", "Paused".
- Live transcript of what the user is saying (large, `text`), and the last assistant reply below it (smaller, `subtext0`, scrollable).
- Loop: listen → on utterance `await viewModel.sendAndWait(text:)` (recognizer paused) → if `speakResponses`, `await speaker.speak(reply)`
  → resume listening. Runs indefinitely until closed. Saying "stop"/"goodbye"/"that's all" ends the session.
- Tapping the orb while speaking interrupts speech and returns to listening (barge-in). Bottom controls: mute/unmute mic, close (X),
  and a small chip showing the silence timeout (tap → menu 0.8/1.2/1.5/2/3/5 s writes `AppSettings.silenceTimeout`).
- Keep screen awake (`UIApplication.shared.isIdleTimerDisabled = true`) while open. Stop `WakeWordListener.shared` on appear, `resumeIfEnabled()` on disappear.
- Permission denied → friendly message with a button opening `UIApplication.openSettingsURLString`.

### `VoiceSettingsSection` — `struct VoiceSettingsSection: View` returning a `Section("Voice")` for the Settings `Form`:
silence-timeout slider 0.5–5 s (step 0.1) with "Nexus replies after X s of silence" caption, speak-responses toggle, voice picker (from
`availableVoices`, with a "Preview" button), speech-rate slider, "Hey Nexus" toggle + wake phrase TextField, footer explaining iOS only lets
it listen while the app is open/listening in the background and that "Hey Siri, talk to Nexus" works anytime. Uses `listRowBackground(palette.mantle)`.

---

## Task B — Tools, Tasks, Memory (files: `Services/OllamaClient.swift`, `ViewModels/ChatViewModel.swift`, `Tools/ToolRegistry.swift`, `Tools/TaskReminderScheduler.swift`, `Views/TasksView.swift`, `Views/MemoryView.swift`, `Views/MessageRow.swift`)

### OllamaClient additions (keep all existing API working)
- `OllamaChatMessage` gains optional `toolCalls: [OllamaToolCall]?` (JSON key `tool_calls`) and `toolName: String?` (`tool_name`);
  keep `init(role:content:images:)` source-compatible via defaulted params.
- `nonisolated struct OllamaToolCall: Codable, Sendable { struct Function: Codable, Sendable { let name: String; let arguments: [String: JSONValue] }; let function: Function }`
  and a `nonisolated enum JSONValue: Codable, Sendable, Hashable` (string/number/bool/null/array/object) with convenience accessors `stringValue`, `doubleValue`, `boolValue`.
- `nonisolated struct OllamaTool: Encodable, Sendable` (type "function", function {name, description, parameters JSON-schema as `JSONValue`}).
- `enum ChatStreamEvent: Sendable { case content(String), thinking(String), toolCalls([OllamaToolCall]) }`
- `func streamChatEvents(model:messages:tools:temperature:) -> AsyncThrowingStream<ChatStreamEvent, Error>` (decode `message.content`,
  `message.thinking`, `message.tool_calls`). Keep `streamChat(...)` (content-only) working by wrapping it.
- `func capabilities(model: String) async throws -> Set<String>` via `POST /api/show {"model": name}` → `capabilities`.

### `ToolRegistry`
- Tools: `add_task(title, notes?, due? ISO-8601 or natural like "tomorrow 9am", priority?)`, `list_tasks(include_completed?)`,
  `complete_task(title_or_id)`, `delete_task(title_or_id)`, `remember(fact)`, `forget(fact_or_id)`, `list_memories()`, `get_current_datetime()`.
- `static func definitions() -> [OllamaTool]`; `func execute(_ call: OllamaToolCall, context: ModelContext) async -> (result: String, activity: String)`
  — `result` is the JSON/text returned to the model, `activity` a short human line ("Added task “Buy milk” · due Tue 9:00 AM").
  Fuzzy title matching (case-insensitive contains). Natural-date parsing via `NSDataDetector`. Never throws; errors become result text.
- `TaskReminderScheduler`: `requestAuthorization()`, `schedule(_ task: TaskItem)` (cancels old `notificationID`, schedules `UNCalendarNotificationTrigger` at `dueDate` if future),
  `cancel(_ task: TaskItem)`. Used by tools and TasksView.

### ChatViewModel
- Tool loop: if `settings.toolsEnabled` and the model's capabilities (cached per model name) include `"tools"`, send tool definitions; when
  the stream yields tool calls, append the assistant tool-call message + `role: "tool"` results to the in-flight request history, execute via
  `ToolRegistry`, and continue streaming (max 5 rounds). Persist only the final assistant `Message`, with `toolActivity` filled. If the server
  responds "does not support tools", retry once without tools and remember that.
- System prompt = `settings.composedSystemPrompt()` + (if any) "\n\nThings you remember about the user:\n- …" from `MemoryItem`s +
  (if tools enabled) a short instruction on when to use tasks/memory tools.
- Thinking: ignore `thinking` events for display; also strip `<think>…</think>` blocks from content before saving/displaying (streamingText too).
- Add `sendAndWait(text:images:)` (see interface above).

### Views
- `TasksView` (NavigationStack, used as a sheet): sections Overdue / Today / Upcoming / No date / Completed; tap circle to complete (strikethrough,
  haptic); swipe delete; "+" opens an add/edit sheet (title, notes, due date toggle + DatePicker, priority segmented). Priority colors: high `red`,
  normal `blue`, low `overlay1`. Schedules/cancels reminders. Empty state. Catppuccin styling like SettingsView. Done button.
- `MemoryView` (sheet): list of memories (swipe delete, add field, edit), explainer text "Nexus adds these to every conversation".
- `MessageRow`: under assistant replies render `message.toolActivity` as small capsule chips (`surface0` background, `subtext0` text,
  SF symbol `checklist` for tasks / `brain` for memory / `wrench.and.screwdriver` otherwise) above the markdown text. Keep everything else.

---

## Task C — Siri & Shortcuts (files: `Intents/AskNexusIntent.swift`, `Intents/StartConversationIntent.swift`, `Intents/AddTaskIntent.swift`, `Intents/NexusShortcuts.swift`)
Use the App Intents framework.
- `AskNexusIntent`: parameter `question: String` (requestValueDialog "What do you want to ask Nexus?"); `@MainActor perform()` creates a
  `Conversation` (title "Siri: <question prefix>"), inserts it into `AppModelContainer.shared.mainContext`, runs
  `ChatViewModel(conversation:context:).sendAndWait(text:)`, returns `.result(value: answer, dialog: IntentDialog(stringLiteral: answer))`.
  `openAppWhenRun = false`. Errors → dialog explaining Nexus couldn't reach the server (Tailscale).
- `StartConversationIntent`: `openAppWhenRun = true`; sets `AppRouter.shared.pendingAction = .startVoice`.
- `AddTaskIntent`: params `title: String`, optional `dueDate: Date`; inserts `TaskItem`, schedules reminder via `TaskReminderScheduler`, dialog "Added …".
- `NexusShortcuts: AppShortcutsProvider` with phrases (each must contain `\(.applicationName)`):
  "Talk to \(.applicationName)", "Start a conversation with \(.applicationName)", "Hey \(.applicationName)" → StartConversationIntent;
  "Ask \(.applicationName)" → AskNexusIntent; "Add a task in \(.applicationName)" → AddTaskIntent. Provide shortTitle + systemImageName.
