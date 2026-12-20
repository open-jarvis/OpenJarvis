import SwiftData

/// Single model container shared by the UI, App Intents and background work.
enum AppModelContainer {
    static let shared: ModelContainer = {
        let schema = Schema([
            Conversation.self, Message.self, TaskItem.self, MemoryItem.self, Skill.self, MCPServer.self,
            CareEvent.self, FocusSession.self,
        ])
        do {
            return try ModelContainer(for: schema, configurations: ModelConfiguration(schema: schema))
        } catch {
            fatalError("Could not create ModelContainer: \(error)")
        }
    }()
}
