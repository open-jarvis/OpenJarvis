import Foundation
import SwiftData

enum TaskPriority: String, Codable, CaseIterable, Identifiable {
    case low, normal, high
    var id: String { rawValue }
}

@Model
final class TaskItem {
    var id: UUID = UUID()
    var title: String = ""
    var notes: String = ""
    var dueDate: Date?
    var isCompleted: Bool = false
    var completedAt: Date?
    var priorityRaw: String = TaskPriority.normal.rawValue
    var createdAt: Date = Date()
    /// Identifier of the pending local notification for `dueDate`, if one was scheduled.
    var notificationID: String?

    var priority: TaskPriority {
        get { TaskPriority(rawValue: priorityRaw) ?? .normal }
        set { priorityRaw = newValue.rawValue }
    }

    init(title: String, notes: String = "", dueDate: Date? = nil, priority: TaskPriority = .normal) {
        self.title = title
        self.notes = notes
        self.dueDate = dueDate
        self.priorityRaw = priority.rawValue
    }
}
