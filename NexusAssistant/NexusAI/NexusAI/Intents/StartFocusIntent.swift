import AppIntents
import SwiftData

struct StartFocusIntent: AppIntent {
    static var title: LocalizedStringResource = "Start Focus"
    static var description = IntentDescription("Start a timed focus session in Nexus.")
    static var openAppWhenRun = false

    @Parameter(title: "Subject")
    var subject: String

    @Parameter(title: "Minutes", default: 50)
    var budgetMinutes: Int

    @MainActor
    func perform() async throws -> some IntentResult {
        let trimmed = subject.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw NexusIntentFailure.missingFocusSubject
        }
        let context = AppModelContainer.shared.mainContext
        guard let session = await FocusService.start(
            subject: trimmed,
            budgetMinutes: max(5, budgetMinutes),
            context: context
        ) else {
            throw NexusIntentFailure.missingFocusSubject
        }
        await TimeChimeService.refreshIfEnabled()
        return .result(dialog: IntentDialog(stringLiteral: "Focus on \(session.subject) for \(session.budgetMinutes) minutes."))
    }
}