import AVFoundation
import Observation
import os
import Speech
import UIKit

/// Background wake-phrase listener; stops when voice mode takes the microphone.
@Observable
final class WakeWordListener {
    static let shared = WakeWordListener()

    var isListening = false

    @ObservationIgnored private let recognizer: SFSpeechRecognizer?
    @ObservationIgnored private let audioEngine = AVAudioEngine()
    @ObservationIgnored private nonisolated let requestBox = OSAllocatedUnfairLock<SFSpeechAudioBufferRecognitionRequest?>(uncheckedState: nil)
    @ObservationIgnored private var recognitionTask: SFSpeechRecognitionTask?
    @ObservationIgnored private var rollingTranscript = ""
    @ObservationIgnored private var sessionStart = Date()
    @ObservationIgnored private var restartTask: Task<Void, Never>?

    private init(locale: Locale = .current) {
        recognizer = SFSpeechRecognizer(locale: locale)
    }

    func start() {
        guard !AppRouter.shared.isVoiceModeActive else { return }
        guard AppSettings.shared.wakeWordEnabled else { return }
        guard let recognizer, recognizer.isAvailable else { return }
        stopInternal()
        do {
            try configureSession()
            try startEngine()
            beginRecognitionRequest()
            isListening = true
        } catch {
            stopInternal()
        }
    }

    func stop() {
        stopInternal()
    }

    func resumeIfEnabled() {
        guard AppSettings.shared.wakeWordEnabled else {
            stop()
            return
        }
        start()
    }

    // MARK: - Internals

    private func stopInternal() {
        restartTask?.cancel()
        restartTask = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        endActiveRequest()
        if audioEngine.isRunning {
            audioEngine.inputNode.removeTap(onBus: 0)
            audioEngine.stop()
        }
        rollingTranscript = ""
        isListening = false
    }

    private func configureSession() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(
            .playAndRecord,
            mode: .voiceChat,
            options: [.defaultToSpeaker, .allowBluetoothHFP, .duckOthers]
        )
        try session.setActive(true, options: .notifyOthersOnDeactivation)
    }

    private func startEngine() throws {
        let input = audioEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        input.removeTap(onBus: 0)
        input.installTap(onBus: 0, bufferSize: 1024, format: format, block: Self.makeTap(for: self))
        audioEngine.prepare()
        try audioEngine.start()
    }

    private func beginRecognitionRequest() {
        guard let recognizer else { return }
        recognitionTask?.cancel()
        endActiveRequest()
        sessionStart = Date()

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.addsPunctuation = false
        if recognizer.supportsOnDeviceRecognition {
            request.requiresOnDeviceRecognition = true
        }
        let old = requestBox.withLockUnchecked { stored in
            let previous = stored
            stored = request
            return previous
        }
        old?.endAudio()

        recognitionTask = recognizer.recognitionTask(with: request, resultHandler: Self.makeResultHandler(for: self))
    }

    private func handleRecognition(text: String?, isFinal: Bool, failed: Bool) {
        if let text {
            rollingTranscript = Self.normalize(text)
            if matchesWakePhrase(rollingTranscript) {
                fireWake()
                return
            }
        }
        let expired = Date().timeIntervalSince(sessionStart) >= 50
        if expired || failed || isFinal {
            scheduleRestart()
        }
    }

    // Audio / recognition callbacks run off the main thread, so they must not inherit MainActor isolation.

    nonisolated private static func makeTap(for owner: WakeWordListener) -> AVAudioNodeTapBlock {
        { [weak owner] buffer, _ in
            owner?.requestBox.withLockUnchecked { $0?.append(buffer) }
        }
    }

    nonisolated private static func makeResultHandler(for owner: WakeWordListener) -> (SFSpeechRecognitionResult?, Error?) -> Void {
        { [weak owner] result, error in
            let text = result?.bestTranscription.formattedString
            let isFinal = result?.isFinal ?? false
            let failed = error != nil
            Task { @MainActor in owner?.handleRecognition(text: text, isFinal: isFinal, failed: failed) }
        }
    }

    private func scheduleRestart() {
        guard isListening else { return }
        restartTask?.cancel()
        restartTask = Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(150))
            guard !Task.isCancelled, isListening else { return }
            beginRecognitionRequest()
        }
    }

    private func endActiveRequest() {
        let old = requestBox.withLockUnchecked { stored in
            let previous = stored
            stored = nil
            return previous
        }
        old?.endAudio()
    }

    private func fireWake() {
        if AppSettings.shared.hapticsEnabled {
            UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        }
        AppRouter.shared.pendingAction = .startVoice
        stopInternal()
    }

    // MARK: - Wake phrase matching

    private func matchesWakePhrase(_ normalized: String) -> Bool {
        let phrase = Self.normalize(AppSettings.shared.wakePhrase)
        var candidates = [phrase, "hey nexus", "hey nexis", "hey lexus", "a nexus"]
        if !phrase.isEmpty, !candidates.contains(phrase) {
            candidates.insert(phrase, at: 0)
        }
        return candidates.contains { normalized.contains($0) }
    }

    private static func normalize(_ text: String) -> String {
        let lowered = text.lowercased()
        let stripped = lowered.replacingOccurrences(
            of: #"[^a-z0-9\s]"#,
            with: " ",
            options: .regularExpression
        )
        return stripped.replacingOccurrences(
            of: #"\s+"#,
            with: " ",
            options: .regularExpression
        ).trimmingCharacters(in: .whitespacesAndNewlines)
    }
}