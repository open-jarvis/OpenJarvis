import AVFoundation
import Observation
import os
import Speech

/// Continuous speech-to-text with silence-based utterance segmentation.
@Observable
final class SpeechRecognizer {
    var transcript = ""
    var isListening = false
    /// Normalized RMS level in 0…1 for UI visualization.
    var audioLevel: Float = 0
    var error: String?

    @ObservationIgnored private let recognizer: SFSpeechRecognizer?
    @ObservationIgnored private let audioEngine = AVAudioEngine()
    @ObservationIgnored private nonisolated let requestBox = OSAllocatedUnfairLock<SFSpeechAudioBufferRecognitionRequest?>(uncheckedState: nil)
    @ObservationIgnored private var recognitionTask: SFSpeechRecognitionTask?
    @ObservationIgnored private var onUtterance: ((String) -> Void)?
    @ObservationIgnored private var isPaused = false
    @ObservationIgnored private var silenceTask: Task<Void, Never>?
    @ObservationIgnored private var committed = ""
    @ObservationIgnored private var partial = ""
    @ObservationIgnored private var delivered = false
    @ObservationIgnored private var awaitingResume = false
    @ObservationIgnored private var lastHeard = Date.distantPast
    @ObservationIgnored private var restartTask: Task<Void, Never>?

    init(locale: Locale = .current) {
        recognizer = SFSpeechRecognizer(locale: locale)
    }

    static func requestAuthorization() async -> Bool {
        let speechOK: Bool = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { status in
                continuation.resume(returning: status == .authorized)
            }
        }
        guard speechOK else { return false }
        return await withCheckedContinuation { continuation in
            AVAudioApplication.requestRecordPermission { granted in
                continuation.resume(returning: granted)
            }
        }
    }

    func start(onUtterance: @escaping (String) -> Void) throws {
        guard let recognizer, recognizer.isAvailable else {
            throw SpeechRecognizerError.unavailable
        }
        stop()
        self.onUtterance = onUtterance
        try configureSession()
        try startEngine()
        beginRecognitionRequest()
        isListening = true
        error = nil
    }

    func pause() {
        isPaused = true
        awaitingResume = true
        silenceTask?.cancel()
        silenceTask = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        endActiveRequest()
        audioLevel = 0
    }

    func resume() {
        guard isListening else { return }
        isPaused = false
        awaitingResume = false
        committed = ""
        partial = ""
        transcript = ""
        lastHeard = Date()
        beginRecognitionRequest()
    }

    func stop() {
        silenceTask?.cancel()
        silenceTask = nil
        restartTask?.cancel()
        restartTask = nil
        recognitionTask?.cancel()
        recognitionTask = nil
        endActiveRequest()
        if audioEngine.isRunning {
            audioEngine.inputNode.removeTap(onBus: 0)
            audioEngine.stop()
        }
        isListening = false
        isPaused = false
        awaitingResume = false
        onUtterance = nil
        audioLevel = 0
    }

    // MARK: - Audio session & engine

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

    // MARK: - Recognition lifecycle

    private func beginRecognitionRequest() {
        guard let recognizer, !isPaused else { return }
        recognitionTask?.cancel()
        recognitionTask = nil
        endActiveRequest()

        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        request.addsPunctuation = true
        if recognizer.supportsOnDeviceRecognition {
            request.requiresOnDeviceRecognition = true
        }
        let old = requestBox.withLockUnchecked { stored in
            let previous = stored
            stored = request
            return previous
        }
        old?.endAudio()
        delivered = false
        lastHeard = Date()

        recognitionTask = recognizer.recognitionTask(with: request, resultHandler: Self.makeResultHandler(for: self))
        scheduleSilenceWatch()
    }

    private func handleRecognition(result: SFSpeechRecognitionResult?, error: Error?) {
        if let result {
            let text = result.bestTranscription.formattedString
            if result.isFinal {
                mergeCommitted(text)
                partial = ""
            } else {
                partial = text
            }
            transcript = Self.join(committed, partial)
            if !partial.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                lastHeard = Date()
            }
            if result.isFinal {
                tryFinalizeUtterance()
            }
        }

        if let error {
            let ns = error as NSError
            let benign = ns.domain == "kAFAssistantErrorDomain" && (ns.code == 216 || ns.code == 1110)
            if !benign, !delivered {
                self.error = error.localizedDescription
            }
        }

        let taskEnded = result?.isFinal == true || error != nil
        if taskEnded, !partial.isEmpty {
            // Keep words heard so far when a request ends mid-utterance (e.g. the recognizer's time limit).
            mergeCommitted(partial)
            partial = ""
        }
        if taskEnded, isListening, !isPaused, !awaitingResume {
            scheduleRecognitionRestart()
        }
    }

    private func scheduleRecognitionRestart() {
        restartTask?.cancel()
        restartTask = Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(120))
            guard !Task.isCancelled, isListening, !isPaused else { return }
            beginRecognitionRequest()
        }
    }

    private func scheduleSilenceWatch() {
        silenceTask?.cancel()
        silenceTask = Task { @MainActor in
            while !Task.isCancelled, isListening, !isPaused {
                try? await Task.sleep(for: .milliseconds(120))
                let quiet = Date().timeIntervalSince(lastHeard)
                let timeout = AppSettings.shared.silenceTimeout
                if quiet >= timeout {
                    tryFinalizeUtterance()
                }
            }
        }
    }

    private func tryFinalizeUtterance() {
        let finalText = Self.join(committed, partial)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !finalText.isEmpty, !delivered, !isPaused else { return }
        delivered = true
        awaitingResume = true
        silenceTask?.cancel()
        recognitionTask?.cancel()
        recognitionTask = nil
        endActiveRequest()
        onUtterance?(finalText)
        committed = ""
        partial = ""
        transcript = ""
        delivered = false
    }

    private func mergeCommitted(_ text: String) {
        let merged = Self.join(committed, text)
        committed = merged
    }

    private func endActiveRequest() {
        let old = requestBox.withLockUnchecked { stored in
            let previous = stored
            stored = nil
            return previous
        }
        old?.endAudio()
    }

    // MARK: - Off-main callbacks

    // These run on audio / recognition threads, so they must not inherit the class's MainActor isolation.

    nonisolated private static func makeTap(for owner: SpeechRecognizer) -> AVAudioNodeTapBlock {
        { [weak owner] buffer, _ in
            guard let owner else { return }
            owner.requestBox.withLockUnchecked { $0?.append(buffer) }
            let level = rmsLevel(buffer)
            Task { @MainActor in owner.audioLevel = level }
        }
    }

    nonisolated private static func makeResultHandler(for owner: SpeechRecognizer) -> (SFSpeechRecognitionResult?, Error?) -> Void {
        { [weak owner] result, error in
            guard let owner else { return }
            nonisolated(unsafe) let result = result
            Task { @MainActor in owner.handleRecognition(result: result, error: error) }
        }
    }

    // MARK: - Helpers

    private static func join(_ a: String, _ b: String) -> String {
        let lhs = a.trimmingCharacters(in: .whitespacesAndNewlines)
        let rhs = b.trimmingCharacters(in: .whitespacesAndNewlines)
        switch (lhs.isEmpty, rhs.isEmpty) {
        case (true, true): return ""
        case (true, false): return rhs
        case (false, true): return lhs
        case (false, false): return "\(lhs) \(rhs)"
        }
    }

    nonisolated private static func rmsLevel(_ buffer: AVAudioPCMBuffer) -> Float {
        guard let data = buffer.floatChannelData?.pointee else { return 0 }
        let count = Int(buffer.frameLength)
        guard count > 0 else { return 0 }
        var sum: Float = 0
        for i in 0..<count { sum += data[i] * data[i] }
        let rms = sqrt(sum / Float(count))
        return min(1, max(0, rms * 12))
    }
}

enum SpeechRecognizerError: LocalizedError {
    case unavailable
    var errorDescription: String? { "Speech recognition is not available on this device." }
}