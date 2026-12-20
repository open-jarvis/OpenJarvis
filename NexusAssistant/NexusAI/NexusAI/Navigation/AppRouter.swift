import Foundation
import Observation

enum AppAction: Equatable {
    case newChat
    case startVoice
    case openTasks
    case openMemory
    case openToday
    case openSettings
}

/// Cross-cutting navigation requests from App Intents, URLs (nexus://voice) and the wake word.
@Observable
final class AppRouter {
    static let shared = AppRouter()
    var pendingAction: AppAction?
    /// True while `VoiceModeView` owns the microphone.
    var isVoiceModeActive = false

    func handle(url: URL) {
        guard url.scheme == "nexus" else { return }
        switch url.host() {
        case "voice": pendingAction = .startVoice
        case "tasks": pendingAction = .openTasks
        case "memory": pendingAction = .openMemory
        case "today": pendingAction = .openToday
        case "settings": pendingAction = .openSettings
        default: pendingAction = .newChat
        }
    }
}
