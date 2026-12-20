import Foundation
import SwiftData

@Model
final class FocusSession {
    var id: UUID = UUID()
    var subject: String = ""
    var startedAt: Date = Date()
    var endedAt: Date?
    var budgetMinutes: Int = 50
    var note: String = ""

    var isActive: Bool { endedAt == nil }

    var elapsedMinutes: Int {
        let end = endedAt ?? Date()
        return max(0, Int(end.timeIntervalSince(startedAt) / 60))
    }

    init(subject: String, budgetMinutes: Int, note: String = "", startedAt: Date = Date()) {
        self.subject = subject
        self.budgetMinutes = budgetMinutes
        self.note = note
        self.startedAt = startedAt
    }
}