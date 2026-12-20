import SwiftUI
import Observation

@Observable
final class AppSettings {
    static let shared = AppSettings()

    @ObservationIgnored private let defaults: UserDefaults

    var serverURL: String { didSet { defaults.set(serverURL, forKey: "serverURL") } }
    var defaultModel: String { didSet { defaults.set(defaultModel, forKey: "defaultModel") } }
    var userName: String { didSet { defaults.set(userName, forKey: "userName") } }
    var aboutMe: String { didSet { defaults.set(aboutMe, forKey: "aboutMe") } }
    var systemPrompt: String { didSet { defaults.set(systemPrompt, forKey: "systemPrompt") } }
    var temperature: Double { didSet { defaults.set(temperature, forKey: "temperature") } }
    var flavor: CatppuccinFlavor { didSet { defaults.set(flavor.rawValue, forKey: "flavor") } }
    var hapticsEnabled: Bool { didSet { defaults.set(hapticsEnabled, forKey: "hapticsEnabled") } }

    // Voice
    /// Seconds of silence after speech before the utterance is sent to the model.
    var silenceTimeout: Double { didSet { defaults.set(silenceTimeout, forKey: "silenceTimeout") } }
    var speakResponses: Bool { didSet { defaults.set(speakResponses, forKey: "speakResponses") } }
    /// AVSpeechSynthesisVoice identifier; empty = best available system voice.
    var voiceIdentifier: String { didSet { defaults.set(voiceIdentifier, forKey: "voiceIdentifier") } }
    /// AVSpeechUtterance rate (0...1, system default ≈ 0.5).
    var speechRate: Double { didSet { defaults.set(speechRate, forKey: "speechRate") } }
    var wakeWordEnabled: Bool { didSet { defaults.set(wakeWordEnabled, forKey: "wakeWordEnabled") } }
    var wakePhrase: String { didSet { defaults.set(wakePhrase, forKey: "wakePhrase") } }

    // Tools
    /// Let the model call tools (tasks, memory, time) when the model supports it.
    var toolsEnabled: Bool { didSet { defaults.set(toolsEnabled, forKey: "toolsEnabled") } }
    /// SearXNG instance used by `web_search` (must have the JSON format enabled). Empty = DuckDuckGo fallback.
    var searxngURL: String { didSet { defaults.set(searxngURL, forKey: "searxngURL") } }
    /// Let thinking models reason before answering. Off = faster replies (Ollama `think: false`).
    var thinkingEnabled: Bool { didSet { defaults.set(thinkingEnabled, forKey: "thinkingEnabled") } }
    /// After each reply, quietly extract durable facts about the user into Memory.
    var autoMemoryEnabled: Bool { didSet { defaults.set(autoMemoryEnabled, forKey: "autoMemoryEnabled") } }

    // Text-to-speech engine
    var ttsEngine: TTSEngine { didSet { defaults.set(ttsEngine.rawValue, forKey: "ttsEngine") } }
    /// Base URL of an OpenAI-compatible TTS server (e.g. Kokoro-FastAPI at http://100.73.71.29:8880).
    var ttsServerURL: String { didSet { defaults.set(ttsServerURL, forKey: "ttsServerURL") } }
    var ttsModel: String { didSet { defaults.set(ttsModel, forKey: "ttsModel") } }
    var ttsVoice: String { didSet { defaults.set(ttsVoice, forKey: "ttsVoice") } }

    // ND Support
    var careRemindersEnabled: Bool { didSet { defaults.set(careRemindersEnabled, forKey: "careRemindersEnabled") } }
    var waterIntervalMin: Int { didSet { defaults.set(waterIntervalMin, forKey: "waterIntervalMin") } }
    var foodIntervalMin: Int { didSet { defaults.set(foodIntervalMin, forKey: "foodIntervalMin") } }
    var bathroomIntervalMin: Int { didSet { defaults.set(bathroomIntervalMin, forKey: "bathroomIntervalMin") } }
    var breakIntervalMin: Int { didSet { defaults.set(breakIntervalMin, forKey: "breakIntervalMin") } }
    var quietStart: String { didSet { defaults.set(quietStart, forKey: "quietStart") } }
    var quietEnd: String { didSet { defaults.set(quietEnd, forKey: "quietEnd") } }
    var timeChimesEnabled: Bool { didSet { defaults.set(timeChimesEnabled, forKey: "timeChimesEnabled") } }
    var timeChimeIntervalMin: Int { didSet { defaults.set(timeChimeIntervalMin, forKey: "timeChimeIntervalMin") } }
    var careNudgeIntervalMin: Int { didSet { defaults.set(careNudgeIntervalMin, forKey: "careNudgeIntervalMin") } }
    var careNudgeSound: Bool { didSet { defaults.set(careNudgeSound, forKey: "careNudgeSound") } }
    var dailyNotificationLimit: Int { didSet { defaults.set(dailyNotificationLimit, forKey: "dailyNotificationLimit") } }
    var minNotificationGapMin: Int { didSet { defaults.set(minNotificationGapMin, forKey: "minNotificationGapMin") } }
    var focusEndAlert: Bool { didSet { defaults.set(focusEndAlert, forKey: "focusEndAlert") } }
    var focusFollowUp: Bool { didSet { defaults.set(focusFollowUp, forKey: "focusFollowUp") } }
    var dashboardURL: String { didSet { defaults.set(dashboardURL, forKey: "dashboardURL") } }
    var syncCareToDashboard: Bool { didSet { defaults.set(syncCareToDashboard, forKey: "syncCareToDashboard") } }

    static let defaultSystemPrompt = "You are Nexus, a helpful, concise personal assistant."

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        serverURL = defaults.string(forKey: "serverURL") ?? "http://100.73.71.29:11434"
        defaultModel = defaults.string(forKey: "defaultModel") ?? "qwen3.5:9b"
        userName = defaults.string(forKey: "userName") ?? ""
        aboutMe = defaults.string(forKey: "aboutMe") ?? ""
        systemPrompt = defaults.string(forKey: "systemPrompt") ?? Self.defaultSystemPrompt
        temperature = defaults.object(forKey: "temperature") as? Double ?? 0.7
        flavor = defaults.string(forKey: "flavor").flatMap(CatppuccinFlavor.init(rawValue:)) ?? .mocha
        hapticsEnabled = defaults.object(forKey: "hapticsEnabled") as? Bool ?? true
        silenceTimeout = defaults.object(forKey: "silenceTimeout") as? Double ?? 1.5
        speakResponses = defaults.object(forKey: "speakResponses") as? Bool ?? true
        voiceIdentifier = defaults.string(forKey: "voiceIdentifier") ?? ""
        speechRate = defaults.object(forKey: "speechRate") as? Double ?? 0.54
        wakeWordEnabled = defaults.object(forKey: "wakeWordEnabled") as? Bool ?? false
        wakePhrase = defaults.string(forKey: "wakePhrase") ?? "hey nexus"
        toolsEnabled = defaults.object(forKey: "toolsEnabled") as? Bool ?? true
        searxngURL = defaults.string(forKey: "searxngURL") ?? "http://100.73.71.29:8888"
        thinkingEnabled = defaults.object(forKey: "thinkingEnabled") as? Bool ?? false
        autoMemoryEnabled = defaults.object(forKey: "autoMemoryEnabled") as? Bool ?? true
        ttsEngine = defaults.string(forKey: "ttsEngine").flatMap(TTSEngine.init(rawValue:)) ?? .system
        ttsServerURL = defaults.string(forKey: "ttsServerURL") ?? "http://100.73.71.29:8880"
        ttsModel = defaults.string(forKey: "ttsModel") ?? "kokoro"
        ttsVoice = defaults.string(forKey: "ttsVoice") ?? "bm_george"
        careRemindersEnabled = defaults.object(forKey: "careRemindersEnabled") as? Bool ?? true
        waterIntervalMin = defaults.object(forKey: "waterIntervalMin") as? Int ?? 75
        foodIntervalMin = defaults.object(forKey: "foodIntervalMin") as? Int ?? 240
        bathroomIntervalMin = defaults.object(forKey: "bathroomIntervalMin") as? Int ?? 150
        breakIntervalMin = defaults.object(forKey: "breakIntervalMin") as? Int ?? 50
        quietStart = defaults.string(forKey: "quietStart") ?? "22:30"
        quietEnd = defaults.string(forKey: "quietEnd") ?? "07:30"
        timeChimesEnabled = defaults.object(forKey: "timeChimesEnabled") as? Bool ?? false
        timeChimeIntervalMin = defaults.object(forKey: "timeChimeIntervalMin") as? Int ?? 60
        careNudgeIntervalMin = defaults.object(forKey: "careNudgeIntervalMin") as? Int ?? 180
        careNudgeSound = defaults.object(forKey: "careNudgeSound") as? Bool ?? false
        dailyNotificationLimit = defaults.object(forKey: "dailyNotificationLimit") as? Int ?? 6
        minNotificationGapMin = defaults.object(forKey: "minNotificationGapMin") as? Int ?? 45
        focusEndAlert = defaults.object(forKey: "focusEndAlert") as? Bool ?? true
        focusFollowUp = defaults.object(forKey: "focusFollowUp") as? Bool ?? false
        dashboardURL = defaults.string(forKey: "dashboardURL") ?? "https://netcup-gateway.taild5c0d3.ts.net"
        syncCareToDashboard = defaults.object(forKey: "syncCareToDashboard") as? Bool ?? true
    }

    var dashboardBaseURL: URL? {
        var raw = dashboardURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        guard !raw.isEmpty else { return nil }
        if !raw.contains("://") { raw = "https://" + raw }
        guard let url = URL(string: raw), let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme), url.host() != nil else { return nil }
        return url
    }

    var baseURL: URL? {
        var raw = serverURL.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        guard !raw.isEmpty else { return nil }
        if !raw.contains("://") { raw = "http://" + raw }
        guard let url = URL(string: raw), let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme), url.host() != nil else { return nil }
        return url
    }

    func composedSystemPrompt() -> String {
        var prompt = systemPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if prompt.isEmpty { prompt = Self.defaultSystemPrompt }
        let name = userName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !name.isEmpty { prompt += "\n\nThe user's name is \(name)." }
        let about = aboutMe.trimmingCharacters(in: .whitespacesAndNewlines)
        if !about.isEmpty { prompt += "\n\nAbout the user:\n\(about)" }
        prompt += "\n\nCurrent date: \(Date().formatted(date: .complete, time: .shortened))."
        return prompt
    }
}

enum TTSEngine: String, CaseIterable, Identifiable {
    /// Apple voices on the iPhone (best with a downloaded Premium/Enhanced voice).
    case system
    /// Neural voices from an OpenAI-compatible `/v1/audio/speech` server on your network.
    case server

    var id: String { rawValue }
    var label: String { self == .system ? "iPhone voice" : "Neural voice (server)" }
}
