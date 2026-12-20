import AppIntents
import Foundation

/// Opens Nexus and starts voice mode (used by Siri phrases and shortcuts).
struct StartConversationIntent: AppIntent {
    static var title: LocalizedStringResource = "Talk to Nexus"
    static var description = IntentDescription("Open Nexus and start a voice conversation.")
    static var openAppWhenRun = true

    @MainActor
    func perform() async throws -> some IntentResult {
        AppRouter.shared.pendingAction = .startVoice
        return .result()
    }
}