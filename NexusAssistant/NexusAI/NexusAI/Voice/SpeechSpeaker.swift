import AVFoundation
import Foundation
import Observation

/// Text-to-speech with a sentence queue so playback can start while the model is still streaming.
@Observable
final class SpeechSpeaker: NSObject, AVSpeechSynthesizerDelegate, AVAudioPlayerDelegate {
    var isSpeaking = false
    /// Last neural TTS server failure (shown in voice mode); cleared on successful server synthesis.
    var lastServerError: String?

    var hasPendingSpeech: Bool {
        !sentenceQueue.isEmpty || isSpeaking || drainTask != nil
    }

    @ObservationIgnored private let synthesizer = AVSpeechSynthesizer()
    @ObservationIgnored private var sentenceQueue: [String] = []
    @ObservationIgnored private var waitContinuations: [CheckedContinuation<Void, Never>] = []
    @ObservationIgnored private var playbackGeneration = UUID()
    @ObservationIgnored private var drainTask: Task<Void, Never>?
    @ObservationIgnored private var systemWatchdogTask: Task<Void, Never>?

    @ObservationIgnored private var currentUtterance: AVSpeechUtterance?
    @ObservationIgnored private var systemSpeakContinuation: CheckedContinuation<Void, Never>?

    @ObservationIgnored private var audioPlayer: AVAudioPlayer?
    @ObservationIgnored private var playerSpeakContinuation: CheckedContinuation<Void, Never>?

    @ObservationIgnored private var serverAudioCache: [String: Data] = [:]
    @ObservationIgnored private var serverPrefetchTasks: [String: Task<Data?, Never>] = [:]
    @ObservationIgnored private let maxServerPrefetchInFlight = 2

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    func enqueue(_ text: String) {
        let cleaned = Self.stripMarkdown(text)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        sentenceQueue.append(cleaned)
        ensureDrainRunning()
        prefetchServerAudioIfNeeded()
    }

    func waitUntilFinished() async {
        if sentenceQueue.isEmpty, !isSpeaking, drainTask == nil { return }
        await withCheckedContinuation { continuation in
            waitContinuations.append(continuation)
        }
    }

    func speak(_ text: String) async {
        stop()
        enqueue(text)
        await waitUntilFinished()
    }

    func stop() {
        playbackGeneration = UUID()
        sentenceQueue.removeAll()
        serverAudioCache.removeAll()
        for task in serverPrefetchTasks.values { task.cancel() }
        serverPrefetchTasks.removeAll()

        if synthesizer.isSpeaking || synthesizer.isPaused {
            synthesizer.stopSpeaking(at: .immediate)
        }
        currentUtterance = nil
        systemSpeakContinuation?.resume()
        systemSpeakContinuation = nil

        audioPlayer?.stop()
        audioPlayer = nil
        playerSpeakContinuation?.resume()
        playerSpeakContinuation = nil

        isSpeaking = false
        drainTask?.cancel()
        drainTask = nil
        systemWatchdogTask?.cancel()
        systemWatchdogTask = nil
        resumeAllWaiters()
    }

    static func availableVoices() -> [AVSpeechSynthesisVoice] {
        AVSpeechSynthesisVoice.speechVoices()
            .filter { $0.language.hasPrefix("en") }
            .sorted { lhs, rhs in
                let ql = qualityRank(lhs.quality)
                let qr = qualityRank(rhs.quality)
                if ql != qr { return ql > qr }
                let rl = regionRank(lhs.language)
                let rr = regionRank(rhs.language)
                if rl != rr { return rl > rr }
                return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
            }
    }

    static func serverVoices() async -> [String] {
        let settings = AppSettings.shared
        guard let base = normalizedTTSBaseURL(settings.ttsServerURL) else { return [] }
        let url = base.appendingPathComponent("v1/audio/voices")
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.timeoutInterval = 20

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else { return [] }

            let json = try JSONSerialization.jsonObject(with: data)
            let rawItems: [Any]
            if let dict = json as? [String: Any], let voices = dict["voices"] as? [Any] {
                rawItems = voices
            } else if let array = json as? [Any] {
                rawItems = array
            } else {
                return []
            }

            var seen = Set<String>()
            var ids: [String] = []
            for item in rawItems {
                let voiceID: String?
                if let s = item as? String {
                    voiceID = s
                } else if let obj = item as? [String: Any] {
                    if let id = obj["id"] as? String {
                        voiceID = id
                    } else if let name = obj["name"] as? String {
                        voiceID = name
                    } else {
                        voiceID = nil
                    }
                } else {
                    voiceID = nil
                }
                guard let voiceID, !voiceID.isEmpty, seen.insert(voiceID).inserted else { continue }
                ids.append(voiceID)
            }

            ids.sort { a, b in
                let aBM = a.hasPrefix("bm_")
                let bBM = b.hasPrefix("bm_")
                if aBM != bBM { return aBM && !bBM }
                return a.localizedCaseInsensitiveCompare(b) == .orderedAscending
            }
            return ids
        } catch {
            return []
        }
    }

    static func stripMarkdown(_ text: String) -> String {
        var result = text

        result = result.replacingOccurrences(
            of: #"```[\s\S]*?```"#,
            with: "code block omitted",
            options: .regularExpression
        )
        result = result.replacingOccurrences(of: #"`([^`]+)`"#, with: "$1", options: .regularExpression)
        result = result.replacingOccurrences(of: #"\[([^\]]+)\]\([^)]*\)"#, with: "$1", options: .regularExpression)
        result = result.replacingOccurrences(of: #"(?m)^#{1,6}\s+"#, with: "", options: .regularExpression)
        result = result.replacingOccurrences(of: "**", with: "")
        result = result.replacingOccurrences(of: "__", with: "")
        result = result.replacingOccurrences(of: "*", with: "")
        result = result.replacingOccurrences(of: "_", with: "")
        result = result.replacingOccurrences(of: #"(?m)^[\-\*\+]\s+"#, with: "", options: .regularExpression)
        result = result.replacingOccurrences(of: #"(?m)^\d+\.\s+"#, with: "", options: .regularExpression)
        result = result.replacingOccurrences(of: #"\n{3,}"#, with: "\n\n", options: .regularExpression)
        return result.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // MARK: - AVSpeechSynthesizerDelegate

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.finishSystemUtterance(utteranceID: id) }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        let id = ObjectIdentifier(utterance)
        Task { @MainActor in self.finishSystemUtterance(utteranceID: id) }
    }

    // MARK: - AVAudioPlayerDelegate

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in self.finishServerPlayback(successful: flag) }
    }

    nonisolated func audioPlayerDecodeErrorDidOccur(_ player: AVAudioPlayer, error: Error?) {
        Task { @MainActor in
            lastServerError = error?.localizedDescription ?? "Audio decode error"
            finishServerPlayback(successful: false)
        }
    }

    // MARK: - Queue drain

    private func ensureDrainRunning() {
        guard drainTask == nil else { return }
        let generation = playbackGeneration
        drainTask = Task { @MainActor in
            await self.runDrainLoop(generation: generation)
        }
    }

    private func runDrainLoop(generation: UUID) async {
        defer {
            if playbackGeneration == generation {
                drainTask = nil
            }
        }

        while playbackGeneration == generation, !sentenceQueue.isEmpty {
            let sentence = sentenceQueue.removeFirst()
            isSpeaking = true
            configureAudioSessionIfNeeded()
            prefetchServerAudioIfNeeded()

            let settings = AppSettings.shared
            if settings.ttsEngine == .server {
                await playServer(sentence: sentence, generation: generation)
            } else {
                await playSystem(sentence: sentence, generation: generation)
            }

            guard playbackGeneration == generation else { break }
        }

        if playbackGeneration == generation {
            isSpeaking = false
            if sentenceQueue.isEmpty {
                resumeAllWaiters()
            }
        }
    }

    private func playSystem(sentence: String, generation: UUID) async {
        let utterance = AVSpeechUtterance(string: sentence)
        utterance.voice = Self.resolvedVoice()
        utterance.rate = Float(AppSettings.shared.speechRate)
        utterance.pitchMultiplier = 0.95
        utterance.postUtteranceDelay = 0
        utterance.prefersAssistiveTechnologySettings = false
        let utteranceID = ObjectIdentifier(utterance)

        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            guard playbackGeneration == generation else {
                continuation.resume()
                return
            }
            systemSpeakContinuation = continuation
            currentUtterance = utterance
            synthesizer.speak(utterance)

            systemWatchdogTask?.cancel()
            systemWatchdogTask = Task { @MainActor in
                let seconds = max(20, Double(sentence.count) * 0.12)
                try? await Task.sleep(for: .seconds(seconds))
                if playbackGeneration == generation,
                   let current = currentUtterance, ObjectIdentifier(current) == utteranceID {
                    synthesizer.stopSpeaking(at: .immediate)
                    finishSystemUtterance(utteranceID: utteranceID)
                }
            }
        }
    }

    private func playServer(sentence: String, generation: UUID) async {
        var data: Data?
        if let cached = serverAudioCache.removeValue(forKey: sentence) {
            data = cached
        } else if let task = serverPrefetchTasks.removeValue(forKey: sentence) {
            data = await task.value
        } else {
            data = await fetchServerAudio(for: sentence)
        }

        guard playbackGeneration == generation else { return }

        guard let data, !data.isEmpty else {
            await playSystem(sentence: sentence, generation: generation)
            return
        }

        do {
            let player = try AVAudioPlayer(data: data)
            player.delegate = self
            player.prepareToPlay()
            audioPlayer = player

            var serverPlayFailed = false
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
                guard playbackGeneration == generation else {
                    continuation.resume()
                    return
                }
                playerSpeakContinuation = continuation
                if !player.play() {
                    lastServerError = lastServerError ?? "Playback failed to start"
                    serverPlayFailed = true
                    finishServerPlayback(successful: false)
                }
            }
            if serverPlayFailed, playbackGeneration == generation {
                await playSystem(sentence: sentence, generation: generation)
            }
        } catch {
            lastServerError = error.localizedDescription
            audioPlayer = nil
            await playSystem(sentence: sentence, generation: generation)
        }
    }

    private func finishSystemUtterance(utteranceID: ObjectIdentifier) {
        guard let current = currentUtterance, ObjectIdentifier(current) == utteranceID else { return }
        currentUtterance = nil
        systemWatchdogTask?.cancel()
        systemWatchdogTask = nil
        systemSpeakContinuation?.resume()
        systemSpeakContinuation = nil
    }

    private func finishServerPlayback(successful: Bool) {
        audioPlayer = nil
        playerSpeakContinuation?.resume()
        playerSpeakContinuation = nil
        if !successful {
            lastServerError = lastServerError ?? "Playback failed"
        } else {
            lastServerError = nil
        }
    }

    private func resumeAllWaiters() {
        let pending = waitContinuations
        waitContinuations = []
        for continuation in pending {
            continuation.resume()
        }
    }

    // MARK: - Server prefetch / fetch

    private func prefetchServerAudioIfNeeded() {
        guard AppSettings.shared.ttsEngine == .server else { return }
        let candidates = sentenceQueue.prefix(3)
        var inFlight = serverPrefetchTasks.count

        for sentence in candidates {
            guard inFlight < maxServerPrefetchInFlight else { break }
            guard serverAudioCache[sentence] == nil, serverPrefetchTasks[sentence] == nil else { continue }
            inFlight += 1
            let prefetchGeneration = playbackGeneration
            serverPrefetchTasks[sentence] = Task { @MainActor in
                let data = await fetchServerAudio(for: sentence)
                serverPrefetchTasks.removeValue(forKey: sentence)
                if playbackGeneration == prefetchGeneration, let data {
                    serverAudioCache[sentence] = data
                }
                return data
            }
        }
    }

    private func fetchServerAudio(for text: String) async -> Data? {
        let settings = AppSettings.shared
        guard let base = Self.normalizedTTSBaseURL(settings.ttsServerURL) else {
            lastServerError = "Invalid TTS server URL"
            return nil
        }

        let url = base.appendingPathComponent("v1/audio/speech")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 20
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        let body: [String: Any] = [
            "model": settings.ttsModel,
            "input": text,
            "voice": settings.ttsVoice,
            "response_format": "mp3",
            "speed": 1.0,
        ]
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)

        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else {
                lastServerError = "Invalid server response"
                return nil
            }
            guard (200..<300).contains(http.statusCode) else {
                let snippet = String(data: data.prefix(200), encoding: .utf8) ?? "HTTP \(http.statusCode)"
                lastServerError = snippet
                return nil
            }
            lastServerError = nil
            return data
        } catch {
            lastServerError = error.localizedDescription
            return nil
        }
    }

    // MARK: - Audio session

    private func configureAudioSessionIfNeeded() {
        let session = AVAudioSession.sharedInstance()
        if session.category == .playAndRecord {
            return
        }
        try? session.setCategory(.playback, mode: .default, options: [.duckOthers])
        try? session.setActive(true)
    }

    // MARK: - System voice resolution

    private static func resolvedVoice() -> AVSpeechSynthesisVoice? {
        let settings = AppSettings.shared
        if !settings.voiceIdentifier.isEmpty,
           let voice = AVSpeechSynthesisVoice(identifier: settings.voiceIdentifier) {
            return voice
        }
        return bestAutomaticVoice()
    }

    private static func bestAutomaticVoice() -> AVSpeechSynthesisVoice? {
        let voices = AVSpeechSynthesisVoice.speechVoices().filter { $0.language.hasPrefix("en") }
        guard !voices.isEmpty else {
            return AVSpeechSynthesisVoice(language: "en-US")
        }

        return voices.max { lhs, rhs in
            let scoreL = voiceScore(lhs)
            let scoreR = voiceScore(rhs)
            if scoreL.quality != scoreR.quality { return scoreL.quality < scoreR.quality }
            if scoreL.region != scoreR.region { return scoreL.region < scoreR.region }
            if scoreL.gender != scoreR.gender { return scoreL.gender < scoreR.gender }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedDescending
        }
    }

    private static func voiceScore(_ voice: AVSpeechSynthesisVoice) -> (quality: Int, region: Int, gender: Int) {
        let quality = qualityRank(voice.quality)
        let region: Int = {
            if voice.language.hasPrefix("en-GB") { return 3 }
            if voice.language.hasPrefix("en-US") { return 2 }
            return 1
        }()
        let gender: Int = voice.gender == .male ? 2 : 1
        return (quality, region, gender)
    }

    private static func qualityRank(_ quality: AVSpeechSynthesisVoiceQuality) -> Int {
        switch quality {
        case .premium: 3
        case .enhanced: 2
        default: 1
        }
    }

    private static func regionRank(_ language: String) -> Int {
        if language.hasPrefix("en-GB") { return 3 }
        if language.hasPrefix("en-US") { return 2 }
        return 1
    }

    private static func normalizedTTSBaseURL(_ raw: String) -> URL? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") { trimmed.removeLast() }
        guard !trimmed.isEmpty else { return nil }
        if !trimmed.contains("://") { trimmed = "http://" + trimmed }
        guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme), url.host() != nil else { return nil }
        return url
    }
}