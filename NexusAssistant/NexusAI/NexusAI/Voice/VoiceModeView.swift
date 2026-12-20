import PhotosUI
import SwiftUI
import UIKit

struct VoiceModeView: View {
  @Bindable var viewModel: ChatViewModel
  let onClose: () -> Void

  init(viewModel: ChatViewModel, onClose: @escaping () -> Void) {
    self._viewModel = Bindable(wrappedValue: viewModel)
    self.onClose = onClose
  }

  @Environment(\.palette) private var palette
  @Environment(AppSettings.self) private var settings

  @State private var recognizer = SpeechRecognizer()
  @State private var speaker = SpeechSpeaker()
  @State private var phase: Phase = .listening
  @State private var micMuted = false
  @State private var lastReply = ""
  @State private var permissionGranted = false
  @State private var permissionChecked = false
  @State private var orbPulse = false
  @State private var ripple = false
  @State private var loopTask: Task<Void, Never>?
  @State private var turnInFlight = false
  @State private var streamSpeechTask: Task<Void, Never>?
  @State private var interruptedThisTurn = false
  @State private var pendingImages: [Data] = []
  @State private var showCamera = false
  @State private var showPhotoLibrary = false
  @State private var pickerItems: [PhotosPickerItem] = []

  private enum Phase: String {
    case listening = "Listening…"
    case thinking = "Thinking…"
    case speaking = "Speaking…"
    case paused = "Paused"

    var isListening: Bool { self == .listening }
  }

  private let exitPhrases: Set<String> = [
    "stop", "goodbye", "bye", "thats all", "that is all", "end conversation",
    "ok stop", "okay stop", "goodbye nexus", "bye nexus", "thanks nexus thats all",
  ]

  var body: some View {
    ZStack {
      palette.crust.ignoresSafeArea()

      if permissionChecked && !permissionGranted {
        permissionDenied
      } else {
        GeometryReader { geo in
          VStack(spacing: 0) {
            Spacer(minLength: 24)

            statusLabel
            voiceOrb
              .padding(.vertical, 28)

            liveTranscript
              .padding(.horizontal, 24)

            assistantReply(minHeight: geo.size.height * 0.45)
              .padding(.horizontal, 24)
              .padding(.top, 12)
              .frame(maxHeight: .infinity, alignment: .top)

            if let serverError = speaker.lastServerError {
              Text(serverError)
                .font(.caption2)
                .foregroundStyle(palette.yellow)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 24)
                .padding(.top, 6)
            }

            Spacer(minLength: 12)

            attachmentStrip
              .padding(.horizontal, 20)
              .padding(.bottom, 8)

            bottomBar
              .padding(.horizontal, 20)
              .padding(.bottom, 28)
          }
        }
      }
    }
    .preferredColorScheme(.dark)
    .task { await bootstrap() }
    .onAppear {
      AppRouter.shared.isVoiceModeActive = true
      WakeWordListener.shared.stop()
      UIApplication.shared.isIdleTimerDisabled = true
    }
    .onDisappear {
      loopTask?.cancel()
      streamSpeechTask?.cancel()
      recognizer.stop()
      speaker.stop()
      UIApplication.shared.isIdleTimerDisabled = false
      AppRouter.shared.isVoiceModeActive = false
      WakeWordListener.shared.resumeIfEnabled()
    }
    .onChange(of: viewModel.isStreaming) { _, streaming in
      if streaming { phase = .thinking }
    }
    .onChange(of: speaker.isSpeaking) { _, speaking in
      if speaking {
        phase = .speaking
      } else if phase == .speaking {
        phase = micMuted ? .paused : .listening
      }
    }
    .fullScreenCover(isPresented: $showCamera) {
      CameraPicker { data in
        pendingImages = Array((pendingImages + [data]).prefix(4))
      }
      .ignoresSafeArea()
    }
    .onChange(of: showCamera) { _, isOpen in
      if isOpen {
        pauseForAttachmentCapture()
      } else {
        resumeAfterAttachmentCapture()
      }
    }
    .onChange(of: showPhotoLibrary) { _, isOpen in
      if isOpen {
        pauseForAttachmentCapture()
      } else {
        resumeAfterAttachmentCapture()
      }
    }
    .onChange(of: pickerItems) { _, items in
      guard !items.isEmpty else { return }
      Task { await loadLibraryImages(items) }
    }
    .photosPicker(
      isPresented: $showPhotoLibrary,
      selection: $pickerItems,
      maxSelectionCount: max(1, 4 - pendingImages.count),
      matching: .images
    )
  }

  // MARK: - Sections

  private var statusLabel: some View {
    Text(phase.rawValue)
      .font(.headline.weight(.semibold))
      .foregroundStyle(palette.subtext0)
      .animation(.easeInOut(duration: 0.2), value: phase)
  }

  private var voiceOrb: some View {
    let levelScale = 1 + CGFloat(recognizer.audioLevel) * 0.22
    let thinkingScale = orbPulse ? 1.06 : 0.96
    let scale: CGFloat = switch phase {
    case .listening: levelScale
    case .thinking: thinkingScale
    case .speaking: ripple ? 1.08 : 1.0
    case .paused: 0.92
    }

    return ZStack {
      Circle()
        .fill(
          RadialGradient(
            colors: [palette.mauve, palette.peach, palette.pink],
            center: .center,
            startRadius: 20,
            endRadius: 140
          )
        )
        .frame(width: 200, height: 200)
        .scaleEffect(scale)
        .shadow(color: palette.mauve.opacity(0.45), radius: 32, y: 8)
        .overlay {
          if phase == .speaking {
            Circle()
              .stroke(palette.peach.opacity(0.55), lineWidth: 3)
              .scaleEffect(ripple ? 1.25 : 1.0)
              .opacity(ripple ? 0 : 0.8)
              .animation(.easeOut(duration: 0.9).repeatForever(autoreverses: false), value: ripple)
          }
        }
        .animation(.spring(response: 0.28, dampingFraction: 0.7), value: scale)
        .onTapGesture { bargeIn() }
    }
    .onAppear {
      withAnimation(.easeInOut(duration: 1.2).repeatForever(autoreverses: true)) {
        orbPulse = true
      }
      ripple = true
    }
    .accessibilityLabel("Voice orb")
    .accessibilityHint("Tap while speaking to interrupt")
  }

  private var liveTranscript: some View {
    Text(recognizer.transcript.isEmpty ? " " : recognizer.transcript)
      .font(.title2.weight(.medium))
      .foregroundStyle(palette.text)
      .multilineTextAlignment(.center)
      .frame(maxWidth: .infinity)
      .frame(minHeight: 72)
      .animation(.easeOut(duration: 0.15), value: recognizer.transcript)
  }

  private var assistantDisplayText: String {
    if viewModel.isStreaming, !viewModel.streamingText.isEmpty {
      return viewModel.streamingText
    }
    return lastReply
  }

  private func assistantReply(minHeight: CGFloat) -> some View {
    let display = assistantDisplayText
    return ScrollViewReader { proxy in
      ScrollView {
        MarkdownText(display.isEmpty ? " " : display)
          .frame(maxWidth: .infinity, alignment: .leading)
        Color.clear
          .frame(height: 1)
          .id("assistantReplyEnd")
      }
      .frame(maxWidth: .infinity, minHeight: minHeight, maxHeight: .infinity, alignment: .topLeading)
      .onChange(of: display) { _, _ in
        withAnimation(.easeOut(duration: 0.15)) {
          proxy.scrollTo("assistantReplyEnd", anchor: .bottom)
        }
      }
      .onAppear {
        proxy.scrollTo("assistantReplyEnd", anchor: .bottom)
      }
    }
    .padding(14)
    .background(palette.mantle, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
  }

  private var attachmentStrip: some View {
    Group {
      if !pendingImages.isEmpty {
        VStack(spacing: 8) {
          ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
              ForEach(Array(pendingImages.enumerated()), id: \.offset) { index, data in
                if let image = UIImage(data: data) {
                  Image(uiImage: image)
                    .resizable()
                    .scaledToFill()
                    .frame(width: 56, height: 56)
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(alignment: .topTrailing) {
                      Button {
                        pendingImages.remove(at: index)
                      } label: {
                        Image(systemName: "xmark.circle.fill")
                          .symbolRenderingMode(.palette)
                          .foregroundStyle(palette.text, palette.crust)
                      }
                      .offset(x: 5, y: -5)
                      .accessibilityLabel("Remove photo")
                    }
                }
              }
            }
          }
          Text("Photo attached - ask about it")
            .font(.caption)
            .foregroundStyle(palette.subtext0)
        }
      }
    }
  }

  private var bottomBar: some View {
    HStack(spacing: 20) {
      Menu {
        if CameraPicker.isAvailable {
          Button {
            showCamera = true
          } label: {
            Label("Take photo", systemImage: "camera")
          }
        }
        if pendingImages.count < 4 {
          Button {
            showPhotoLibrary = true
          } label: {
            Label("Choose from library", systemImage: "photo.on.rectangle")
          }
        }
      } label: {
        Image(systemName: "photo.on.rectangle.angled")
          .font(.title3)
          .frame(width: 48, height: 48)
          .background(palette.surface0, in: Circle())
      }
      .foregroundStyle(palette.text)
      .accessibilityLabel("Add photo")
      .disabled(pendingImages.count >= 4)

      Button { toggleMute() } label: {
        Image(systemName: micMuted ? "mic.slash.fill" : "mic.fill")
          .font(.title3)
          .frame(width: 48, height: 48)
          .background(palette.surface0, in: Circle())
      }
      .foregroundStyle(micMuted ? palette.red : palette.text)
      .accessibilityLabel(micMuted ? "Unmute microphone" : "Mute microphone")

      silenceChip

      Button(action: onClose) {
        Image(systemName: "xmark")
          .font(.title3.weight(.semibold))
          .frame(width: 48, height: 48)
          .background(palette.surface0, in: Circle())
      }
      .foregroundStyle(palette.text)
      .accessibilityLabel("Close voice mode")
    }
  }

  private var silenceChip: some View {
    Menu {
      ForEach([0.8, 1.2, 1.5, 2.0, 3.0, 5.0], id: \.self) { value in
        Button {
          settings.silenceTimeout = value
        } label: {
          if abs(settings.silenceTimeout - value) < 0.01 {
            Label("\(value, format: .number.precision(.fractionLength(1))) s", systemImage: "checkmark")
          } else {
            Text("\(value, format: .number.precision(.fractionLength(1))) s")
          }
        }
      }
    } label: {
      Text("\(settings.silenceTimeout, format: .number.precision(.fractionLength(1))) s silence")
        .font(.caption.weight(.medium))
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(palette.surface1, in: Capsule())
        .foregroundStyle(palette.subtext0)
    }
    .accessibilityLabel("Silence timeout")
  }

  private var permissionDenied: some View {
    VStack(spacing: 20) {
      Image(systemName: "mic.slash")
        .font(.system(size: 48))
        .foregroundStyle(palette.overlay0)
      Text("Nexus needs microphone and speech access to listen.")
        .font(.body)
        .foregroundStyle(palette.text)
        .multilineTextAlignment(.center)
        .padding(.horizontal, 32)
      Button("Open Settings") {
        if let url = URL(string: UIApplication.openSettingsURLString) {
          UIApplication.shared.open(url)
        }
      }
      .buttonStyle(.borderedProminent)
      .tint(palette.mauve)
      Button("Close", action: onClose)
        .foregroundStyle(palette.subtext0)
    }
  }

  // MARK: - Flow

  private func bootstrap() async {
    let granted = await SpeechRecognizer.requestAuthorization()
    guard !Task.isCancelled else { return }
    permissionGranted = granted
    permissionChecked = true
    guard granted else { return }
    startListening()
  }

  private func startListening() {
    loopTask?.cancel()
    do {
      try recognizer.start { utterance in
        guard !turnInFlight else { return }
        recognizer.pause()
        Task { await handleUtterance(utterance) }
      }
      phase = micMuted ? .paused : .listening
    } catch {
      recognizer.error = error.localizedDescription
    }
  }

  private func handleUtterance(_ text: String) async {
    let normalized = text.lowercased()
      .replacingOccurrences(of: "[^a-z ]", with: "", options: .regularExpression)
      .split(separator: " ").joined(separator: " ")
    guard !normalized.isEmpty || text.contains(where: \.isNumber) || !pendingImages.isEmpty else {
      if !micMuted { recognizer.resume() }
      return
    }
    if exitPhrases.contains(normalized) {
      onClose()
      return
    }
    guard !micMuted else { return }

    let imagesToSend = pendingImages
    if !imagesToSend.isEmpty {
      if await viewModel.modelSupportsVision() == false {
        let message = "This model can't see images. Switch to a vision model like qwen3.5:9b."
        lastReply = message
        phase = .speaking
        await speaker.speak(message)
        if micMuted {
          phase = .paused
        } else {
          recognizer.resume()
          phase = .listening
        }
        return
      }
    }

    turnInFlight = true
    defer { turnInFlight = false }

    if !imagesToSend.isEmpty {
      pendingImages = []
    }

    interruptedThisTurn = false
    phase = .thinking

    let speechTracker = StreamingSpeechTracker()

    if settings.speakResponses {
      streamSpeechTask = Task { @MainActor in
        while !Task.isCancelled, !interruptedThisTurn {
          if viewModel.isStreaming || !viewModel.streamingText.isEmpty {
            let cleaned = SpeechSpeaker.stripMarkdown(viewModel.streamingText)
            speechTracker.lastStreamedCleaned = cleaned
            let remainder = Self.substring(fromCharacterOffset: speechTracker.spokenOffset, in: cleaned)
            let (complete, consumed) = Self.completeSentencesAndConsumed(in: remainder, includeIncomplete: false)
            guard !interruptedThisTurn else { break }
            for sentence in complete {
              speaker.enqueue(sentence)
            }
            speechTracker.spokenOffset += consumed
          } else if !viewModel.isStreaming {
            break
          }
          try? await Task.sleep(for: .milliseconds(120))
        }
      }
    }

    let reply = await viewModel.sendAndWait(text: text, images: imagesToSend)
    streamSpeechTask?.cancel()
    streamSpeechTask = nil

    if interruptedThisTurn {
      if micMuted {
        phase = .paused
      } else {
        recognizer.resume()
        phase = .listening
      }
      return
    }

    if let reply {
      lastReply = reply
      if settings.speakResponses {
        let finalCleaned = SpeechSpeaker.stripMarkdown(reply)
        let tail: String
        if speechTracker.spokenOffset == 0 {
          tail = finalCleaned
        } else if finalCleaned.hasPrefix(String(speechTracker.lastStreamedCleaned.prefix(speechTracker.spokenOffset))) {
          tail = Self.substring(fromCharacterOffset: speechTracker.spokenOffset, in: finalCleaned)
        } else {
          let start = min(speechTracker.spokenOffset, finalCleaned.count)
          tail = Self.substring(fromCharacterOffset: start, in: finalCleaned)
        }
        let trimmedTail = tail.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedTail.isEmpty {
          let sentences = Self.completeSentences(in: trimmedTail, includeIncomplete: true)
          for sentence in sentences {
            speaker.enqueue(sentence)
          }
        }
        await speaker.waitUntilFinished()
      }
    } else if let error = viewModel.errorMessage {
      lastReply = error
      phase = .speaking
      await speaker.speak("Sorry, I couldn't get a reply. Check that Tailscale is connected.")
    }

    if micMuted {
      phase = .paused
    } else {
      recognizer.resume()
      phase = .listening
    }
  }

  private func pauseForAttachmentCapture() {
    recognizer.pause()
    speaker.stop()
  }

  private func resumeAfterAttachmentCapture() {
    guard !turnInFlight, !micMuted else { return }
    recognizer.resume()
    phase = .listening
  }

  private func loadLibraryImages(_ items: [PhotosPickerItem]) async {
    var loaded: [Data] = []
    for item in items {
      if let data = try? await item.loadTransferable(type: Data.self),
         let jpeg = ComposerView.downscaledJPEG(data) {
        loaded.append(jpeg)
      }
    }
    pendingImages = Array((pendingImages + loaded).prefix(4))
    pickerItems = []
  }

  private func toggleMute() {
    micMuted.toggle()
    if micMuted {
      recognizer.pause()
      phase = .paused
    } else {
      recognizer.resume()
      phase = .listening
    }
  }

  private func bargeIn() {
    guard speaker.isSpeaking || speaker.hasPendingSpeech else { return }
    interruptedThisTurn = true
    streamSpeechTask?.cancel()
    streamSpeechTask = nil
    viewModel.stop()
    speaker.stop()
    if micMuted {
      phase = .paused
    } else {
      recognizer.resume()
      phase = .listening
    }
  }

  // MARK: - Sentence chunking (for streaming TTS)

  @MainActor
  private final class StreamingSpeechTracker {
    var spokenOffset = 0
    var lastStreamedCleaned = ""
  }

  private static func substring(fromCharacterOffset offset: Int, in text: String) -> String {
    guard offset > 0, offset < text.count else {
      if offset >= text.count { return "" }
      return text
    }
    let index = text.index(text.startIndex, offsetBy: offset)
    return String(text[index...])
  }

  private static let abbreviatedPeriods: Set<String> = [
    "dr", "mr", "mrs", "ms", "prof", "sr", "jr", "vs", "etc", "eg", "ie",
    "u.s", "a.m", "p.m", "st", "dept", "approx", "est", "govt",
  ]

  /// Returns finalized sentence chunks (merged to at least ~20 characters when possible).
  static func completeSentences(in text: String, includeIncomplete: Bool) -> [String] {
    let (raw, _) = splitSentences(in: text, includeIncomplete: includeIncomplete)
    return mergeShortChunks(raw, minimum: 20)
  }

  static func completeSentencesAndConsumed(in text: String, includeIncomplete: Bool) -> (sentences: [String], consumed: Int) {
    let (raw, consumed) = splitSentences(in: text, includeIncomplete: includeIncomplete)
    return (mergeShortChunks(raw, minimum: 20), consumed)
  }

  private static func splitSentences(in text: String, includeIncomplete: Bool) -> ([String], Int) {
    guard !text.isEmpty else { return ([], 0) }
    let chars = Array(text)
    var sentences: [String] = []
    var start = 0
    var index = 0

    func isDecimalPoint(at i: Int) -> Bool {
    guard i > 0, i + 1 < chars.count, chars[i] == "." else { return false }
    return chars[i - 1].isNumber && chars[i + 1].isNumber
    }

    func isAbbreviationPeriod(at i: Int) -> Bool {
      guard chars[i] == "." else { return false }
      var word = ""
      var j = i - 1
      while j >= 0, chars[j].isLetter || chars[j] == "." {
        if chars[j].isLetter { word.insert(chars[j], at: word.startIndex) }
        j -= 1
      }
      let lower = word.lowercased()
      if abbreviatedPeriods.contains(lower) { return true }
      if lower == "e" && i + 1 < chars.count, chars[i + 1] == "g" { return true }
      return false
    }

    while index < chars.count {
      let char = chars[index]

      if char == "\n" {
        let next = index + 1 < chars.count ? chars[index + 1] : " "
        if next.isWhitespace || index + 1 == chars.count {
          let chunk = String(chars[start...index]).trimmingCharacters(in: .whitespacesAndNewlines)
          if !chunk.isEmpty { sentences.append(chunk) }
          start = index + 1
        }
      } else if char == "!" || char == "?" {
        let chunk = String(chars[start...index]).trimmingCharacters(in: .whitespacesAndNewlines)
        if !chunk.isEmpty { sentences.append(chunk) }
        start = index + 1
      } else if char == "." {
        if !isDecimalPoint(at: index), !isAbbreviationPeriod(at: index) {
          let after = index + 1
          let next = after < chars.count ? chars[after] : " "
          if next.isWhitespace || after == chars.count {
            let chunk = String(chars[start...index]).trimmingCharacters(in: .whitespacesAndNewlines)
            if !chunk.isEmpty { sentences.append(chunk) }
            start = index + 1
          }
        }
      }
      index += 1
    }

    if includeIncomplete, start < chars.count {
      let tail = String(chars[start...]).trimmingCharacters(in: .whitespacesAndNewlines)
      if !tail.isEmpty { sentences.append(tail) }
    }

    let consumed = includeIncomplete ? chars.count : start
    return (sentences, consumed)
  }

  private static func mergeShortChunks(_ chunks: [String], minimum: Int) -> [String] {
    guard !chunks.isEmpty else { return [] }
    var merged: [String] = []
    var buffer = ""

    func flush() {
      guard !buffer.isEmpty else { return }
      if let last = merged.last, last.count < minimum {
        merged[merged.count - 1] = last + " " + buffer
      } else {
        merged.append(buffer)
      }
      buffer = ""
    }

    for chunk in chunks {
      let piece = chunk.trimmingCharacters(in: .whitespacesAndNewlines)
      guard !piece.isEmpty else { continue }
      if buffer.isEmpty {
        buffer = piece
      } else if buffer.count < minimum {
        buffer += " " + piece
      } else {
        flush()
        buffer = piece
      }
    }
    flush()

    if merged.count >= 2, let last = merged.last, last.count < minimum {
      let penultimate = merged[merged.count - 2]
      merged[merged.count - 2] = penultimate + " " + last
      merged.removeLast()
    }

    return merged
  }
}