import AppIntents
import Foundation
import SwiftData

/// Siri / Shortcuts entry point: add a task with an optional due date.
struct AddTaskIntent: AppIntent {
    static var title: LocalizedStringResource = "Add Task"
    static var description = IntentDescription("Add a reminder task in Nexus.")
    static var openAppWhenRun = false

    @Parameter(title: "Title")
    var title: String

    @Parameter(title: "Due Date")
    var dueDate: Date?

    @MainActor
    func perform() async throws -> some IntentResult {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw NexusIntentFailure.missingTaskTitle
        }

        let context = AppModelContainer.shared.mainContext
        let task = TaskItem(title: trimmed, dueDate: dueDate)
        context.insert(task)
        try? context.save()

        await TaskReminderScheduler.schedule(task)

        let dialogText = AddTaskIntent.confirmation(for: trimmed, dueDate: dueDate)
        return .result(dialog: IntentDialog(stringLiteral: dialogText))
    }

    private static func confirmation(for title: String, dueDate: Date?) -> String {
        guard let dueDate else { return "Added \(title)." }
        let when = dueDate.formatted(date: .abbreviated, time: .shortened)
        return "Added \(title), due \(when)."
    }
}