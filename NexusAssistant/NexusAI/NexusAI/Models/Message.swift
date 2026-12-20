import Foundation
import SwiftData

enum MessageRole: String, Codable {
    case system, user, assistant, tool
}

@Model
final class Message {
    var id: UUID = UUID()
    var roleRaw: String = MessageRole.user.rawValue
    var content: String = ""
    var createdAt: Date = Date()
    @Attribute(.externalStorage) var imageData: [Data] = []
    var isError: Bool = false
    /// Human-readable log of tools the assistant used while producing this message, e.g. "Added task “Buy milk”".
    var toolActivity: [String] = []
    var conversation: Conversation?

    var role: MessageRole {
        get { MessageRole(rawValue: roleRaw) ?? .user }
        set { roleRaw = newValue.rawValue }
    }

    init(role: MessageRole, content: String, images: [Data] = [], isError: Bool = false) {
        self.roleRaw = role.rawValue
        self.content = content
        self.imageData = images
        self.isError = isError
    }
}
