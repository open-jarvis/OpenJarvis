import SwiftUI
import SwiftData

struct RootView: View {
    @Environment(\.palette) private var palette
    @Environment(AppSettings.self) private var settings
    @Environment(\.modelContext) private var modelContext
    @Environment(\.scenePhase) private var scenePhase
    @State private var router = AppRouter.shared
    @State private var selection: Conversation?
    @State private var compactColumn: NavigationSplitViewColumn = .detail
    @State private var voiceConversationID: UUID?
    @State private var showTasks = false
    @State private var showMemory = false
    @State private var showToday = false
    @State private var showSettings = false

    var body: some View {
        NavigationSplitView(preferredCompactColumn: $compactColumn) {
            ConversationListView(
                selection: $selection,
                onNewChat: { newChat() },
                onOpenTasks: { showTasks = true },
                onOpenMemory: { showMemory = true },
                onOpenToday: { showToday = true }
            )
        } detail: {
            NavigationStack {
                if let conversation = selection {
                    ChatView(
                        conversation: conversation,
                        startVoice: voiceConversationID == conversation.id,
                        onNewChat: { newChat() },
                        onVoiceStarted: { voiceConversationID = nil },
                        onOpenSettings: { showSettings = true },
                        onOpenToday: { showToday = true }
                    )
                    .id(conversation.id)
                } else {
                    palette.base.ignoresSafeArea()
                }
            }
        }
        .sheet(isPresented: $showTasks) { TasksView() }
        .sheet(isPresented: $showMemory) { MemoryView() }
        .sheet(isPresented: $showToday) { TodayView() }
        .sheet(isPresented: $showSettings) { SettingsView() }
        .onAppear {
            if selection == nil { newChat() }
            if let action = router.pendingAction { handle(action) }
        }
        .onChange(of: selection) { _, newValue in
            if newValue != nil { compactColumn = .detail }
        }
        .onChange(of: router.pendingAction) { _, action in
            if let action { handle(action) }
        }
        .onChange(of: settings.wakeWordEnabled) { _, enabled in
            if enabled { WakeWordListener.shared.resumeIfEnabled() } else { WakeWordListener.shared.stop() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active {
                WakeWordListener.shared.resumeIfEnabled()
                Task {
                    let ctx = modelContext
                    await CareService.rescheduleAllReminders(context: ctx)
                    await TimeChimeService.refreshIfEnabled()
                    await CareService.flushSyncQueue()
                }
            }
        }
    }

    private func handle(_ action: AppAction) {
        router.pendingAction = nil
        switch action {
        case .newChat:
            newChat()
        case .startVoice:
            showTasks = false
            showMemory = false
            newChat(startVoice: true)
        case .openTasks:
            showTasks = true
        case .openMemory:
            showMemory = true
        case .openToday:
            showToday = true
        case .openSettings:
            showTasks = false
            showMemory = false
            showSettings = true
        }
    }

    /// Starts a fresh conversation; it is only persisted once the first message is sent.
    private func newChat(startVoice: Bool = false) {
        let conversation = Conversation(model: settings.defaultModel)
        voiceConversationID = startVoice ? conversation.id : nil
        selection = conversation
        compactColumn = .detail
    }
}
