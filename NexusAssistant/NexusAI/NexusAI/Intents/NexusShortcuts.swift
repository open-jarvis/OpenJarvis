import AppIntents

/// Registers Siri phrases and Shortcuts for Nexus.
struct NexusShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: StartConversationIntent(),
            phrases: [
                "Talk to \(.applicationName)",
                "Start a conversation with \(.applicationName)",
                "Hey \(.applicationName)",
            ],
            shortTitle: "Talk to Nexus",
            systemImageName: "waveform.circle.fill"
        )
        AppShortcut(
            intent: AskNexusIntent(),
            phrases: [
                "Ask \(.applicationName)",
            ],
            shortTitle: "Ask Nexus",
            systemImageName: "bubble.left.and.bubble.right.fill"
        )
        AppShortcut(
            intent: AddTaskIntent(),
            phrases: [
                "Add a task in \(.applicationName)",
            ],
            shortTitle: "Add Task",
            systemImageName: "checklist"
        )
        AppShortcut(
            intent: LogCareIntent(),
            phrases: [
                "Log water in \(.applicationName)",
                "Log food in \(.applicationName)",
                "Log a break in \(.applicationName)",
                "Log care in \(.applicationName)",
            ],
            shortTitle: "Log Care",
            systemImageName: "heart.fill"
        )
        AppShortcut(
            intent: StartFocusIntent(),
            phrases: [
                "Start focus in \(.applicationName)",
                "Begin focus in \(.applicationName)",
            ],
            shortTitle: "Start Focus",
            systemImageName: "timer"
        )
    }
}