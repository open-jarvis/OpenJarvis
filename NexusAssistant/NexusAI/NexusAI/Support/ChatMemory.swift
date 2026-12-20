import Foundation
import SwiftData

/// Manages conversation history persistence using SwiftData.
/// Provides methods to load, save, search, and delete conversations.
final class ChatMemory {
    private let context: ModelContext

    init(context: ModelContext) {
        self.context = context
    }

    /// Save a conversation.
    func saveConversation(_ conversation: Conversation) {
        conversation.updatedAt = Date()
        if conversation.modelContext == nil {
            context.insert(conversation)
        }
        do {
            try context.save()
        } catch {
            print("[ChatMemory] Failed to save conversation: \(error)")
        }
    }

    /// Load the most recent conversation, or nil if none exist.
    func loadRecentConversation() -> Conversation? {
        let descriptor = FetchDescriptor<Conversation>(sortBy: [SortDescriptor(\.updatedAt, order: .reverse)])
        guard let conv = try? context.fetch(descriptor).first else { return nil }
        return conv
    }

    /// Load all conversations ordered newest first.
    func loadAllConversations() -> [Conversation] {
        let descriptor = FetchDescriptor<Conversation>(sortBy: [SortDescriptor(\.updatedAt, order: .reverse)])
        return (try? context.fetch(descriptor)) ?? []
    }

    /// Search conversations by title.
    func searchConversations(query: String) -> [Conversation] {
        let escaped = query.replacingOccurrences(of: "'", with: "''")
        let descriptor = FetchDescriptor<Conversation>(
            predicate: #Predicate<Conversation>{ $0.title.localizedStandardContains(escaped) }
        )
        return (try? context.fetch(descriptor)) ?? []
    }

    /// Delete a conversation and all its messages.
    func deleteConversation(_ conversation: Conversation) {
        conversation.messages.removeAll()
        context.delete(conversation)
        do {
            try context.save()
        } catch {
            print("[ChatMemory] Failed to delete conversation: \(error)")
        }
    }

    /// Clear all conversations.
    func clearAll() {
        let descriptor = FetchDescriptor<Conversation>()
        let conversations = (try? context.fetch(descriptor)) ?? []
        for conv in conversations {
            deleteConversation(conv)
        }
    }
}
