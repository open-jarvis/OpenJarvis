import SwiftUI

struct SettingsView: View {
    @Environment(AppSettings.self) private var settings
    @Environment(\.palette) private var palette
    @Environment(\.dismiss) private var dismiss

    @State private var models: [OllamaModelInfo] = []
    @State private var loadingModels = false
    @State private var testResult: TestResult?
    @State private var testing = false
    @State private var showSkills = false
    @State private var showPlugins = false
    @State private var showImport = false

    private enum TestResult {
        case success(String), failure(String)
    }

    var body: some View {
        @Bindable var settings = settings

        NavigationStack {
            Form {
                Section {
                    TextField("http://100.x.y.z:11434", text: $settings.serverURL)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                    Button {
                        Task { await testConnection() }
                    } label: {
                        HStack {
                            Label("Test connection", systemImage: "antenna.radiowaves.left.and.right")
                            Spacer()
                            if testing { ProgressView() }
                        }
                    }
                    .disabled(testing)
                    if let testResult {
                        switch testResult {
                        case let .success(version):
                            Label("Connected — Ollama \(version)", systemImage: "checkmark.circle.fill")
                                .foregroundStyle(palette.green)
                        case let .failure(message):
                            Label(message, systemImage: "xmark.octagon.fill")
                                .foregroundStyle(palette.red)
                                .font(.footnote)
                        }
                    }
                } header: {
                    header("Ollama server")
                } footer: {
                    Text("Use your computer's Tailscale IP (100.x.y.z) or MagicDNS name, e.g. http://my-mac.tailnet-name.ts.net:11434")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                Section {
                    if loadingModels {
                        ProgressView()
                    } else if models.isEmpty {
                        TextField("Model name", text: $settings.defaultModel)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                    } else {
                        Picker("Default model", selection: $settings.defaultModel) {
                            if !models.contains(where: { $0.name == settings.defaultModel }) {
                                Text(settings.defaultModel).tag(settings.defaultModel)
                            }
                            ForEach(models) { model in
                                Text(model.name).tag(model.name)
                            }
                        }
                    }
                    Button("Refresh models") { Task { await loadModels() } }
                } header: {
                    header("Model")
                }
                .listRowBackground(palette.mantle)

                Section {
                    TextField("Your name", text: $settings.userName)
                        .textContentType(.givenName)
                    VStack(alignment: .leading, spacing: 6) {
                        Text("About you")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(palette.subtext1)
                        TextEditor(text: $settings.aboutMe)
                            .frame(minHeight: 110)
                            .scrollContentBackground(.hidden)
                            .foregroundStyle(palette.text)
                            .overlay(alignment: .topLeading) {
                                if settings.aboutMe.isEmpty {
                                    Text("Work, interests, location, how you like answers…")
                                        .foregroundStyle(palette.overlay0)
                                        .padding(.top, 8)
                                        .padding(.leading, 5)
                                        .allowsHitTesting(false)
                                }
                            }
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("System prompt")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(palette.subtext1)
                        TextEditor(text: $settings.systemPrompt)
                            .frame(minHeight: 90)
                            .scrollContentBackground(.hidden)
                            .foregroundStyle(palette.text)
                    }
                    VStack(alignment: .leading) {
                        HStack {
                            Text("Temperature")
                            Spacer()
                            Text(settings.temperature, format: .number.precision(.fractionLength(2)))
                                .foregroundStyle(palette.subtext0)
                                .monospacedDigit()
                        }
                        Slider(value: $settings.temperature, in: 0...1.5, step: 0.05)
                    }
                } header: {
                    header("Personalization")
                } footer: {
                    Text("Sent to the model at the start of every chat so it knows who you are.")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                VoiceSettingsSection()

                Section {
                    Toggle("Let Nexus use tools", isOn: $settings.toolsEnabled)
                    Toggle("Learn about me automatically", isOn: $settings.autoMemoryEnabled)
                    Toggle("Think before answering", isOn: $settings.thinkingEnabled)
                    Button { showSkills = true } label: {
                        Label("Skills", systemImage: "wand.and.stars")
                    }
                    Button { showPlugins = true } label: {
                        Label("Plugins (MCP servers)", systemImage: "puzzlepiece.extension")
                    }
                } header: {
                    header("Abilities")
                } footer: {
                    Text("Tools let Nexus search the web, find places near you, check weather, manage tasks and your calendar, and remember things. Use a model that supports tools, such as qwen3.5:9b. Thinking makes answers slower but more careful.")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                WebSearchSettingsSection()
                    .listRowBackground(palette.mantle)

                SupportSettingsSection()
                    .listRowBackground(palette.mantle)

                Section {
                    Button { showImport = true } label: {
                        Label("Import from Claude", systemImage: "square.and.arrow.down")
                    }
                } header: {
                    header("Your data")
                } footer: {
                    Text("Bring your Claude conversations, memories and projects into Nexus.")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                Section {
                    ForEach(CatppuccinFlavor.allCases) { flavor in
                        Button {
                            settings.flavor = flavor
                        } label: {
                            HStack {
                                FlavorSwatch(palette: flavor.palette)
                                Text(flavor.displayName)
                                    .foregroundStyle(palette.text)
                                Spacer()
                                if settings.flavor == flavor {
                                    Image(systemName: "checkmark")
                                        .foregroundStyle(palette.accent)
                                }
                            }
                        }
                    }
                    Toggle("Haptics", isOn: $settings.hapticsEnabled)
                } header: {
                    header("Appearance")
                }
                .listRowBackground(palette.mantle)

                Section {
                    LabeledContent("Version", value: appVersion)
                    Text("Make sure the Tailscale app is connected on this device, and that Ollama on your computer listens on all interfaces: OLLAMA_HOST=0.0.0.0")
                        .font(.footnote)
                        .foregroundStyle(palette.subtext0)
                } header: {
                    header("About")
                }
                .listRowBackground(palette.mantle)
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .foregroundStyle(palette.text)
            .navigationTitle("Settings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .task { await loadModels() }
            .sheet(isPresented: $showSkills) { SkillsView() }
            .sheet(isPresented: $showPlugins) { PluginsView() }
            .sheet(isPresented: $showImport) { ImportView() }
        }
        .environment(\.palette, settings.flavor.palette)
        .tint(settings.flavor.palette.accent)
        .preferredColorScheme(.dark)
    }

    private func header(_ title: String) -> some View {
        Text(title).foregroundStyle(palette.overlay2)
    }

    private var appVersion: String {
        let info = Bundle.main.infoDictionary
        let version = info?["CFBundleShortVersionString"] as? String ?? "1.0"
        let build = info?["CFBundleVersion"] as? String ?? "1"
        return "\(version) (\(build))"
    }

    private func testConnection() async {
        guard let url = settings.baseURL else {
            testResult = .failure(OllamaError.invalidURL.localizedDescription)
            return
        }
        testing = true
        defer { testing = false }
        do {
            testResult = .success(try await OllamaClient(baseURL: url).version())
            await loadModels()
        } catch {
            testResult = .failure(error.localizedDescription)
        }
    }

    private func loadModels() async {
        guard let url = settings.baseURL else { return }
        loadingModels = true
        defer { loadingModels = false }
        models = (try? await OllamaClient(baseURL: url).listModels()) ?? []
    }
}

private struct FlavorSwatch: View {
    let palette: Palette

    var body: some View {
        HStack(spacing: -6) {
            ForEach(Array([palette.base, palette.mauve, palette.peach, palette.green].enumerated()), id: \.offset) { _, color in
                Circle()
                    .fill(color)
                    .frame(width: 18, height: 18)
                    .overlay(Circle().strokeBorder(palette.crust, lineWidth: 1.5))
            }
        }
        .accessibilityHidden(true)
    }
}
