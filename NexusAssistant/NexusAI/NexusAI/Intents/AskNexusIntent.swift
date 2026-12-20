import AppIntents
import Foundation
import SwiftData

/// Siri / Shortcuts entry point: ask Nexus a question without opening the app.
struct AskNexusIntent: AppIntent {
    static var title: LocalizedStringResource = "Ask Nexus"
    static var description = IntentDescription("Send a question to Nexus and hear the reply.")
    static var openAppWhenRun = false

    @Parameter(
        title: "Question",
        requestValueDialog: IntentDialog("What do you want to ask Nexus?")
    )
    var question: String

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let trimmed = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw NexusIntentFailure.emptyQuestion
        }

        let context = AppModelContainer.shared.mainContext
        let prefix = String(trimmed.prefix(40)).trimmingCharacters(in: .whitespacesAndNewlines)
        let conversation = Conversation(
            title: "Siri: \(prefix)",
            model: AppSettings.shared.defaultModel
        )
        context.insert(conversation)
        try? context.save()

        let viewModel = ChatViewModel(conversation: conversation, context: context)
        guard let answer = await viewModel.sendAndWait(text: trimmed),
              !answer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        else {
            let detail = viewModel.errorMessage?
                .trimmingCharacters(in: .whitespacesAndNewlines)
            throw NexusIntentFailure.serverUnreachable(detail)
        }

        return .result(value: answer, dialog: IntentDialog(stringLiteral: answer))
    }
}

enum NexusIntentFailure: Swift.Error, CustomLocalizedStringResourceConvertible {
    case emptyQuestion
    case missingTaskTitle
    case missingFocusSubject
    case serverUnreachable(String?)

    var localizedStringResource: LocalizedStringResource {
        switch self {
        case .emptyQuestion:
            return "Please say what you want to ask Nexus."
        case .missingTaskTitle:
            return "Please say what task you want to add."
        case .missingFocusSubject:
            return "Please say what you want to focus on."
        case .serverUnreachable(let detail):
            if let detail, !detail.isEmpty {
                return LocalizedStringResource(stringLiteral: detail)
            }
            return "Nexus couldn't reach the server. Make sure the Tailscale app is connected on this device and Ollama is running."
        }
    }
}