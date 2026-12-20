import Foundation
import SwiftData

/// A durable fact about the user that is added to every conversation's system prompt.
@Model
final class MemoryItem {
    var id: UUID = UUID()
    var content: String = ""
    var createdAt: Date = Date()

    init(content: String) {
        self.content = content
    }
}
