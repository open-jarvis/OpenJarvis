import AVFoundation
import SwiftUI

struct VoiceSettingsSection: View {
    @Environment(AppSettings.self) private var settings
    @Environment(\.palette) private var palette

    @State private var speaker = SpeechSpeaker()
    @State private var previewing = false
    @State private var serverVoices: [String] = []

    private static let preferredKokoroBritishMale = ["bm_george", "bm_lewis", "bm_fable", "bm_daniel"]

    private var voices: [AVSpeechSynthesisVoice] {
        SpeechSpeaker.availableVoices()
    }

    var body: some View {
        @Bindable var settings = settings

        return Section {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Silence before reply")
                    Spacer()
                    Text(settings.silenceTimeout, format: .number.precision(.fractionLength(1)))
                        .foregroundStyle(palette.subtext0)
                        .monospacedDigit()
                }
                Slider(value: $settings.silenceTimeout, in: 0.5...5, step: 0.1)
                Text("Nexus replies after \(settings.silenceTimeout, format: .number.precision(.fractionLength(1))) s of silence")
                    .font(.footnote)
                    .foregroundStyle(palette.overlay1)
            }

            Toggle("Speak responses", isOn: $settings.speakResponses)

            Picker("Speech engine", selection: $settings.ttsEngine) {
                ForEach(TTSEngine.allCases) { engine in
                    Text(engine.label).tag(engine)
                }
            }

            if settings.ttsEngine == .server {
                TextField("TTS server URL", text: $settings.ttsServerURL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)

                TextField("Model", text: $settings.ttsModel)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()

                HStack {
                    TextField("Voice", text: $settings.ttsVoice)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()

                    if !serverVoices.isEmpty {
                        Menu {
                            ForEach(serverVoices, id: \.self) { voice in
                                Button {
                                    settings.ttsVoice = voice
                                } label: {
                                    if settings.ttsVoice == voice {
                                        Label(voiceLabel(forServerVoice: voice), systemImage: "checkmark")
                                    } else {
                                        Text(voiceLabel(forServerVoice: voice))
                                    }
                                }
                            }
                        } label: {
                            Image(systemName: "chevron.up.chevron.down")
                                .foregroundStyle(palette.subtext0)
                        }
                    }
                }
            } else {
                Picker("Voice", selection: $settings.voiceIdentifier) {
                    Text("Best available (British male, then US)").tag("")
                    ForEach(voices, id: \.identifier) { voice in
                        Text(systemVoiceLabel(voice)).tag(voice.identifier)
                    }
                }
            }

            Button {
                Task { await previewVoice() }
            } label: {
                HStack {
                    Label("Preview voice", systemImage: "speaker.wave.2.fill")
                    Spacer()
                    if previewing { ProgressView() }
                }
            }
            .disabled(previewing)

            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Speech rate")
                    Spacer()
                    Text(settings.speechRate, format: .number.precision(.fractionLength(2)))
                        .foregroundStyle(palette.subtext0)
                        .monospacedDigit()
                }
                Slider(value: $settings.speechRate, in: 0.35...0.65, step: 0.01)
            }

            Toggle("Hey Nexus", isOn: $settings.wakeWordEnabled)
            TextField("Wake phrase", text: $settings.wakePhrase)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .disabled(!settings.wakeWordEnabled)
        } header: {
            Text("Voice")
                .foregroundStyle(palette.overlay2)
        } footer: {
            footerText
        }
        .listRowBackground(palette.mantle)
        .task(id: settings.ttsEngine) {
            guard settings.ttsEngine == .server else { return }
            serverVoices = await SpeechSpeaker.serverVoices()
        }
        .onChange(of: settings.ttsServerURL) { _, _ in
            guard settings.ttsEngine == .server else { return }
            Task { serverVoices = await SpeechSpeaker.serverVoices() }
        }
    }

  @ViewBuilder
    private var footerText: some View {
        if settings.ttsEngine == .server {
            Text("Kokoro runs on ai-nuc at port 8880 (see server/kokoro/docker-compose.yml).")
                .foregroundStyle(palette.overlay1)
        } else {
            VStack(alignment: .leading, spacing: 8) {
                Text("For a natural iPhone voice, download a Premium or Enhanced English voice in the iOS Settings app → Accessibility → Read & Speak (called Spoken Content on older iOS) → Voices → English. Or use Neural voice (server) above.")
                Text("iOS only listens for \"\(settings.wakePhrase)\" while this app is open or listening in the background. Say \"Hey Siri, talk to Nexus\" anytime to start a conversation.")
            }
            .foregroundStyle(palette.overlay1)
        }
    }

    private func systemVoiceLabel(_ voice: AVSpeechSynthesisVoice) -> String {
        let quality = switch voice.quality {
        case .premium: "Premium"
        case .enhanced: "Enhanced"
        default: "Default"
        }
        let region = voice.language.hasPrefix("en-GB") ? "UK" : voice.language.hasPrefix("en-US") ? "US" : voice.language
        return "\(voice.name) · \(quality) · \(region)"
    }

    private func voiceLabel(forServerVoice voice: String) -> String {
        if Self.preferredKokoroBritishMale.contains(voice) {
            return "\(voice) · British male"
        }
        return voice
    }

    private func previewVoice() async {
        previewing = true
        defer { previewing = false }
        await speaker.speak("Hello, I'm Nexus. How can I help you today?")
    }
}