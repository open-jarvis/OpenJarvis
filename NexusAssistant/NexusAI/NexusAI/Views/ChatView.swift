import SwiftUI
import SwiftData

struct ChatView: View {
    let conversation: Conversation
    var startVoice = false
    let onNewChat: () -> Void
    var onVoiceStarted: () -> Void = {}
    var onOpenSettings: () -> Void = {}
    var onOpenToday: () -> Void = {}

    @Environment(\.modelContext) private var context
    @State private var viewModel: ChatViewModel?

    var body: some View {
        Group {
            if let viewModel {
                ChatScreen(
                    viewModel: viewModel,
                    startVoice: startVoice,
                    onNewChat: onNewChat,
                    onVoiceStarted: onVoiceStarted,
                    onOpenSettings: onOpenSettings,
                    onOpenToday: onOpenToday
                )
            } else {
                Color.clear
            }
        }
        .onAppear {
            if viewModel == nil {
                viewModel = ChatViewModel(conversation: conversation, context: context)
            }
        }
    }
}

private enum ConnectionState {
    case unknown, online(String), offline(String)
}

private struct ChatScreen: View {
    @Bindable var viewModel: ChatViewModel
    let startVoice: Bool
    let onNewChat: () -> Void
    let onVoiceStarted: () -> Void
    let onOpenSettings: () -> Void
    let onOpenToday: () -> Void

    @Environment(\.palette) private var palette
    @Environment(AppSettings.self) private var settings

    @State private var draft = ""
    @State private var models: [OllamaModelInfo] = []
    @State private var connection: ConnectionState = .unknown
    @State private var showVoice = false

    private let bottomID = "bottom"

    private var messages: [Message] { viewModel.conversation.sortedMessages }

    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    if messages.isEmpty && !viewModel.isStreaming {
                        EmptyChatView(name: settings.userName) { suggestion in
                            draft = suggestion
                        }
                    } else {
                        LazyVStack(alignment: .leading, spacing: 20) {
                            ForEach(messages) { message in
                                MessageRow(
                                    message: message,
                                    canRegenerate: message.id == messages.last?.id && message.role == .assistant && !viewModel.isStreaming,
                                    onRegenerate: viewModel.regenerate,
                                    onDelete: { viewModel.delete(message) }
                                )
                                .id(message.id)
                            }
                            if viewModel.isStreaming {
                                StreamingRow(text: viewModel.streamingText)
                            }
                            Color.clear.frame(height: 1).id(bottomID)
                        }
                        .padding(.horizontal, 16)
                        .padding(.vertical, 16)
                    }
                }
                .defaultScrollAnchor(.bottom)
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: messages.count) {
                    withAnimation(.easeOut(duration: 0.25)) { proxy.scrollTo(bottomID, anchor: .bottom) }
                }
                .onChange(of: viewModel.streamingText) {
                    proxy.scrollTo(bottomID, anchor: .bottom)
                }
            }

            if let error = viewModel.errorMessage {
                ErrorBanner(message: error, onRetry: {
                    viewModel.errorMessage = nil
                    viewModel.regenerate()
                }, onDismiss: { viewModel.errorMessage = nil })
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            ComposerView(
                text: $draft,
                isStreaming: viewModel.isStreaming,
                onSend: { text, images in viewModel.send(text: text, images: images) },
                onStop: viewModel.stop
            )
        }
        .animation(.easeInOut(duration: 0.2), value: viewModel.errorMessage)
        .background(palette.base.ignoresSafeArea())
        .navigationBarTitleDisplayMode(.inline)
        .toolbarBackground(palette.base, for: .navigationBar)
        .toolbar {
            ToolbarItem(placement: .principal) { modelMenu }
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button(action: onOpenToday) { Image(systemName: "sun.max") }
                    .accessibilityLabel("Today")
                Button { showVoice = true } label: { Image(systemName: "waveform") }
                    .accessibilityLabel("Conversation mode")
                    .disabled(viewModel.isStreaming)
                Button(action: onNewChat) { Image(systemName: "square.and.pencil") }
                    .accessibilityLabel("New chat")
                Button(action: onOpenSettings) { Image(systemName: "gearshape") }
                    .accessibilityLabel("Settings")
            }
        }
        .fullScreenCover(isPresented: $showVoice) {
            VoiceModeView(viewModel: viewModel) { showVoice = false }
        }
        .onAppear {
            if startVoice {
                onVoiceStarted()
                showVoice = true
            }
        }
        .task(id: settings.serverURL) { await refreshServer() }
    }

    private var modelMenu: some View {
        Menu {
            if models.isEmpty {
                Text(connectionDescription)
            }
            ForEach(models) { model in
                Button {
                    viewModel.conversation.model = model.name
                    settings.defaultModel = model.name
                } label: {
                    if model.name == viewModel.conversation.model {
                        Label(model.name, systemImage: "checkmark")
                    } else {
                        Text(model.name)
                    }
                }
            }
            Divider()
            Button { Task { await refreshServer() } } label: {
                Label("Refresh", systemImage: "arrow.clockwise")
            }
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(connectionColor)
                    .frame(width: 7, height: 7)
                Text(viewModel.conversation.model.isEmpty ? settings.defaultModel : viewModel.conversation.model)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(palette.text)
                    .lineLimit(1)
                Image(systemName: "chevron.down")
                    .font(.caption2.weight(.bold))
                    .foregroundStyle(palette.overlay1)
            }
        }
        .accessibilityLabel("Model: \(viewModel.conversation.model)")
    }

    private var connectionColor: Color {
        switch connection {
        case .unknown: palette.overlay0
        case .online: palette.green
        case .offline: palette.red
        }
    }

    private var connectionDescription: String {
        switch connection {
        case .unknown: "Connecting…"
        case let .online(version): "Ollama \(version) — no models installed"
        case let .offline(error): error
        }
    }

    /// If the configured model isn't installed on the server, fall back to one that is.
    private func selectInstalledModelIfNeeded() {
        let names = Set(models.map(\.name))
        let chatModels = models.filter { !$0.name.localizedCaseInsensitiveContains("embed") }
        // Prefer plain library models over cloud-proxied or Hugging Face imports.
        let preferred = chatModels.first { !$0.name.hasSuffix(":cloud") && !$0.name.hasPrefix("hf.co/") }
        guard let fallback = (preferred ?? chatModels.first)?.name else { return }
        if !names.contains(settings.defaultModel) {
            settings.defaultModel = names.contains("qwen3.5:9b") ? "qwen3.5:9b" : fallback
        }
        // v1.2: the tiny llama3.2:3b fallback is poor at tool use; move to qwen3.5:9b once if it's installed.
        let upgradeKey = "modelUpgrade.v1_2"
        if !UserDefaults.standard.bool(forKey: upgradeKey), names.contains("qwen3.5:9b") {
            UserDefaults.standard.set(true, forKey: upgradeKey)
            if settings.defaultModel == "llama3.2:3b" {
                settings.defaultModel = "qwen3.5:9b"
                if messages.isEmpty { viewModel.conversation.model = settings.defaultModel }
            }
        }
        if messages.isEmpty, !names.contains(viewModel.conversation.model) {
            viewModel.conversation.model = settings.defaultModel
        }
    }

    private func refreshServer() async {
        guard let url = settings.baseURL else {
            connection = .offline(OllamaError.invalidURL.localizedDescription)
            return
        }
        let client = OllamaClient(baseURL: url)
        do {
            let version = try await client.version()
            connection = .online(version)
            models = try await client.listModels()
            selectInstalledModelIfNeeded()
        } catch is CancellationError {
        } catch {
            connection = .offline(error.localizedDescription)
        }
    }
}

// MARK: - Empty state

private struct EmptyChatView: View {
    let name: String
    let onSuggestion: (String) -> Void
    @Environment(\.palette) private var palette

    private let suggestions: [(icon: String, text: String)] = [
        ("sun.max", "Give me my daily briefing"),
        ("mappin.and.ellipse", "What's good for lunch near me?"),
        ("tag", "Find the best price on "),
        ("brain.head.profile", "Remember that "),
    ]

    private var greeting: String {
        let hour = Calendar.current.component(.hour, from: .now)
        let part = switch hour {
        case 5..<12: "Good morning"
        case 12..<17: "Good afternoon"
        default: "Good evening"
        }
        let trimmed = name.trimmingCharacters(in: .whitespaces)
        return trimmed.isEmpty ? part : "\(part), \(trimmed)"
    }

    var body: some View {
        VStack(spacing: 28) {
            Spacer(minLength: 60)
            VStack(spacing: 14) {
                Image(systemName: "sparkle")
                    .font(.system(size: 40, weight: .medium))
                    .foregroundStyle(palette.peach)
                    .symbolEffect(.pulse, options: .repeat(2))
                Text(greeting)
                    .font(.system(.largeTitle, design: .serif))
                    .foregroundStyle(palette.text)
                    .multilineTextAlignment(.center)
                Text("How can I help you today?")
                    .font(.callout)
                    .foregroundStyle(palette.subtext0)
            }
            VStack(spacing: 10) {
                ForEach(suggestions, id: \.text) { suggestion in
                    Button { onSuggestion(suggestion.text) } label: {
                        HStack(spacing: 12) {
                            Image(systemName: suggestion.icon)
                                .foregroundStyle(palette.mauve)
                                .frame(width: 22)
                            Text(suggestion.text.trimmingCharacters(in: CharacterSet(charactersIn: ": ")))
                                .foregroundStyle(palette.subtext1)
                            Spacer()
                        }
                        .font(.subheadline)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 13)
                        .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14))
                        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(palette.surface0))
                    }
                    .buttonStyle(.plain)
                }
            }
            .frame(maxWidth: 520)
        }
        .padding(.horizontal, 20)
        .frame(maxWidth: .infinity)
    }
}

// MARK: - Error banner

private struct ErrorBanner: View {
    let message: String
    let onRetry: () -> Void
    let onDismiss: () -> Void
    @Environment(\.palette) private var palette

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundStyle(palette.red)
            Text(message)
                .font(.footnote)
                .foregroundStyle(palette.text)
                .frame(maxWidth: .infinity, alignment: .leading)
            Button("Retry", action: onRetry)
                .font(.footnote.weight(.semibold))
                .foregroundStyle(palette.red)
            Button(action: onDismiss) {
                Image(systemName: "xmark").font(.caption.weight(.bold))
            }
            .foregroundStyle(palette.overlay1)
            .accessibilityLabel("Dismiss error")
        }
        .padding(12)
        .background(palette.red.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(palette.red.opacity(0.35)))
        .padding(.horizontal, 16)
        .padding(.bottom, 6)
    }
}
