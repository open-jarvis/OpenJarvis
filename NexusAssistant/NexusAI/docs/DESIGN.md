# NexusAI — Design Spec

iPhone/iPad SwiftUI app: a Claude-app-style chat client for a self-hosted **Ollama** server reached over **Tailscale**.
Target: iOS 27, Xcode 27, Swift 5 language mode, `SWIFT_DEFAULT_ACTOR_ISOLATION = MainActor` (everything is MainActor by default;
mark pure value types / networking helpers `nonisolated` where they must run off-main). No third-party packages.

The Xcode project uses a **file-system synchronized group**: any `.swift` file placed under `NexusAI/NexusAI/` is compiled automatically.
Do NOT edit `project.pbxproj`. Do NOT put an `Info.plist` inside `NexusAI/NexusAI/`.

Always dark. Catppuccin palettes (Mocha default, Frappé, Macchiato selectable).

## File ownership (exact paths, relative to `NexusAI/NexusAI/`)

| Area | Files |
|---|---|
| Theme & settings | `Theme/Catppuccin.swift`, `Settings/AppSettings.swift`, `Views/SettingsView.swift` |
| Data & network | `Models/Conversation.swift`, `Models/Message.swift`, `Services/OllamaClient.swift` |
| Chat UI | `NexusAIApp.swift`, `ViewModels/ChatViewModel.swift`, `Views/RootView.swift`, `Views/ConversationListView.swift`, `Views/ChatView.swift`, `Views/MessageRow.swift`, `Views/MarkdownText.swift`, `Views/ComposerView.swift` |

Files to DELETE: `ContentView.swift`, `Item.swift`, `Models/ChatMessage.swift`, `Services/OllamaService.swift`, `Views/MessageBubble.swift`.

## Public interfaces (every task must match these EXACTLY)

### Theme/Catppuccin.swift
```swift
import SwiftUI
enum CatppuccinFlavor: String, CaseIterable, Identifiable, Codable { case mocha, macchiato, frappe
    var id: String { rawValue }
    var displayName: String   // "Mocha", "Macchiato", "Frappé"
    var palette: Palette
}
struct Palette: Equatable {
    // official Catppuccin hex values for each flavor
    let rosewater, flamingo, pink, mauve, red, maroon, peach, yellow, green, teal, sky, sapphire, blue, lavender: Color
    let text, subtext1, subtext0, overlay2, overlay1, overlay0, surface2, surface1, surface0, base, mantle, crust: Color
    var accent: Color { mauve }
}
extension Color { init(hex: UInt32) }           // 0xRRGGBB
extension EnvironmentValues { @Entry var palette: Palette = CatppuccinFlavor.mocha.palette }
```

### Settings/AppSettings.swift
```swift
import SwiftUI
import Observation
@Observable final class AppSettings {
    static let shared = AppSettings()
    var serverURL: String        // default "http://100.73.71.29:11434"; persisted in UserDefaults key "serverURL"
    var defaultModel: String     // default "llama3.1:8b"; key "defaultModel"
    var userName: String         // default ""; key "userName"  (used in greeting)
    var aboutMe: String          // default ""; key "aboutMe"   (personal info the assistant should know)
    var systemPrompt: String     // default "You are Nexus, a helpful, concise personal assistant."; key "systemPrompt"
    var temperature: Double      // default 0.7; key "temperature"
    var flavor: CatppuccinFlavor // default .mocha; key "flavor"
    var hapticsEnabled: Bool     // default true; key "hapticsEnabled"
    // every property persists to UserDefaults.standard in didSet, loaded in init
    var baseURL: URL?            // parsed serverURL, trimmed, trailing "/" removed; nil if invalid. Adds "http://" if scheme missing.
    /// Full system message sent as first message: systemPrompt + (if userName non-empty) "\n\nThe user's name is X." + (if aboutMe non-empty) "\n\nAbout the user:\n<aboutMe>" + "\n\nCurrent date: <formatted now>."
    func composedSystemPrompt() -> String
}
```

### Models (SwiftData)
```swift
// Models/Conversation.swift
import SwiftData; import Foundation
@Model final class Conversation {
    var id: UUID
    var title: String              // default "New chat"
    var createdAt: Date
    var updatedAt: Date
    var model: String
    var isPinned: Bool             // default false
    @Relationship(deleteRule: .cascade, inverse: \Message.conversation) var messages: [Message]
    init(title: String = "New chat", model: String)
    var sortedMessages: [Message]  // messages sorted by createdAt ascending
}
// Models/Message.swift
enum MessageRole: String, Codable { case system, user, assistant }
@Model final class Message {
    var id: UUID
    var roleRaw: String
    var content: String
    var createdAt: Date
    @Attribute(.externalStorage) var imageData: [Data]   // JPEG data for attached images, default []
    var isError: Bool             // default false
    var conversation: Conversation?
    var role: MessageRole { get set }  // wraps roleRaw
    init(role: MessageRole, content: String, images: [Data] = [], isError: Bool = false)
}
```

### Services/OllamaClient.swift
```swift
import Foundation
struct OllamaChatMessage: Codable, Sendable { let role: String; let content: String; let images: [String]? } // images = base64
struct OllamaModelInfo: Codable, Sendable, Identifiable, Hashable { let name: String; let size: Int64?; var id: String { name } }
enum OllamaError: LocalizedError { case invalidURL, http(Int, String), decoding, server(String), unreachable(String)
    var errorDescription: String? }   // friendly messages; unreachable should mention checking Tailscale is connected
nonisolated struct OllamaClient: Sendable {
    let baseURL: URL
    init(baseURL: URL)
    /// POST /api/chat with stream:true, options {temperature}. Parses NDJSON lines via URLSession.bytes(for:).lines.
    /// Yields content deltas. Finishes when a line has done:true. Throws OllamaError.server if a line has "error".
    /// Must respect Task cancellation (stop generation). Request timeout 300s.
    func streamChat(model: String, messages: [OllamaChatMessage], temperature: Double) -> AsyncThrowingStream<String, Error>
    /// Non-streaming single reply (stream:false); used for title generation.
    func complete(model: String, messages: [OllamaChatMessage], temperature: Double) async throws -> String
    func listModels() async throws -> [OllamaModelInfo]   // GET /api/tags, sorted by name
    func version() async throws -> String                  // GET /api/version -> "version"; timeout 8s
}
```
Map URLError (cannotConnectToHost, timedOut, notConnectedToInternet, cannotFindHost, networkConnectionLost) to `.unreachable`.

### ViewModels/ChatViewModel.swift
```swift
@Observable final class ChatViewModel {
    init(conversation: Conversation, context: ModelContext, settings: AppSettings = .shared)
    let conversation: Conversation
    var isStreaming: Bool
    var streamingText: String        // live text of the in-flight assistant reply
    var errorMessage: String?
    func send(text: String, images: [Data])  // appends user Message, starts stream, appends assistant Message on finish (or partial on stop/error; error -> isError message + errorMessage), saves context, bumps updatedAt; auto-titles after first exchange via complete() with prompt "Write a 3-6 word title for this conversation. Reply with only the title." (strip quotes/periods)
    func stop()
    func regenerate()                // delete last assistant message and resend history
    func delete(_ message: Message)
}
```
History sent = [system: settings.composedSystemPrompt()] + sortedMessages (excluding isError) mapped to OllamaChatMessage (images base64).

## UI (Claude-app feel)
- `NexusAIApp`: `ModelContainer` for [Conversation, Message]; `RootView()`; `.preferredColorScheme(.dark)`; inject `.environment(\.palette, settings.flavor.palette)` and `.environment(AppSettings.shared)`; `.tint(palette.accent)`.
- `RootView`: `NavigationSplitView` — sidebar `ConversationListView` (selection binding), detail `ChatView(conversation:)` or new-chat empty state. On launch, open a fresh empty chat. iPhone collapses naturally.
- `ConversationListView`: "New chat" button (square.and.pencil) in toolbar, `.searchable`, sections Pinned / Today / Yesterday / Previous 7 Days / Older by updatedAt; swipe to delete, context menu Rename (alert with TextField) / Pin / Delete; gear button opens `SettingsView` sheet. Background `palette.mantle`, `.scrollContentBackground(.hidden)`.
- `ChatView`: background `palette.base`. Empty state: large greeting "Good morning/afternoon/evening, {userName}" in serif-ish `.title` with a sparkle icon in `peach`, and 4 suggestion chips. Messages in `ScrollView` + `LazyVStack`, auto-scroll to bottom while streaming (`.defaultScrollAnchor(.bottom)` / ScrollViewReader). Toolbar: model picker Menu (title = current model, loads `listModels`, changes `conversation.model`), and a connection dot (green/red from `version()`). Error banner in `red` with Retry.
- `MessageRow`: user → right-aligned bubble `surface0`, text `text`, corner 18, max width ~85%, shows image thumbnails. Assistant → full width, no bubble, leading small avatar circle in `mauve`, `MarkdownText`. Context menu: Copy, Regenerate (last assistant only), Delete. Streaming row shows blinking cursor / typing dots when text empty.
- `MarkdownText`: split on ``` fences. Prose blocks: split on blank lines; headings (#, ##, ###) bold sized; bullet/numbered lines; otherwise `Text(AttributedString(markdown:, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))`. Code blocks: `crust` background, rounded 10, header row with language label + Copy button, monospaced horizontally scrollable text, `.textSelection(.enabled)`.
- `ComposerView`: rounded container `surface0`, multiline `TextField(axis: .vertical)` lineLimit 1...6, `PhotosPicker` (plus / photo button) for up to 4 images (downscale to max 1024px, JPEG 0.7), thumbnails with remove x, send button (arrow.up circle filled `mauve`) that becomes stop button (stop.fill) while streaming. Haptic on send if enabled.
- `SettingsView` (NavigationStack, Form, `.scrollContentBackground(.hidden)` on `palette.base`): Server (URL field w/ keyboard .URL, no autocap; "Test connection" shows version or error), Model (Picker from listModels, refresh), Personalization (name, "About you" TextEditor, system prompt TextEditor, temperature slider 0–1.5), Appearance (flavor picker with color swatches), Haptics toggle, About (version, Tailscale tip text: "Make sure the Tailscale app is connected on this device and Ollama is started with OLLAMA_HOST=0.0.0.0"). Done button.
