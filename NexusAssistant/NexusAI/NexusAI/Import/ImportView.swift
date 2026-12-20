import SwiftUI
import SwiftData
import UniformTypeIdentifiers

struct ImportView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext

    @AppStorage("claudeImportMemories") private var importMemories = true
    @AppStorage("claudeImportProjectsAsSkills") private var importProjectsAsSkills = false

    @State private var showFileImporter = false
    @State private var isWorking = false
    @State private var progress: Double = 0
    @State private var statusMessage = ""
    @State private var errorMessage: String?
    @State private var summary: ImportSummary?

    @State private var isExtracting = false
    @State private var memoryCandidates: [String] = []
    @State private var selectedMemories: Set<String> = []

    private var baseURL: URL? { AppSettings.shared.baseURL }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    instructionsSection
                    optionsSection
                    actionSection

                    if isWorking || isExtracting {
                        progressSection
                    }

                    if let errorMessage {
                        Text(errorMessage)
                            .font(.subheadline)
                            .foregroundStyle(palette.red)
                            .padding()
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(palette.mantle)
                            .clipShape(RoundedRectangle(cornerRadius: 10))
                    }

                    if let summary {
                        summarySection(summary)
                    }

                    if summary != nil, !memoryCandidates.isEmpty {
                        memoryCandidatesSection
                    }

                    if summary != nil, memoryCandidates.isEmpty, !isExtracting {
                        extractButtonSection
                    }
                }
                .padding()
            }
            .background(palette.base)
            .scrollContentBackground(.hidden)
            .navigationTitle("Import from Claude")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .fileImporter(
                isPresented: $showFileImporter,
                allowedContentTypes: [.zip, .json],
                allowsMultipleSelection: false
            ) { result in
                handleFileImport(result)
            }
        }
    }

    // MARK: - Sections

    private var instructionsSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("How to export", systemImage: "arrow.down.doc")
                .font(.headline)
                .foregroundStyle(palette.text)

            VStack(alignment: .leading, spacing: 8) {
                stepRow(1, "On claude.ai, open Settings → Privacy.")
                stepRow(2, "Tap Export data and confirm the request.")
                stepRow(3, "Open the email on your iPhone and download the .zip.")
                stepRow(4, "Save the export to Files, then choose it below.")
            }
            .font(.subheadline)
            .foregroundStyle(palette.subtext0)
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.mantle)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func stepRow(_ number: Int, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text("\(number).")
                .fontWeight(.semibold)
                .foregroundStyle(palette.mauve)
                .frame(width: 22, alignment: .trailing)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var optionsSection: some View {
        VStack(spacing: 0) {
            Toggle(isOn: $importMemories) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Import memories")
                        .foregroundStyle(palette.text)
                    Text("Adds facts from memories.json when present.")
                        .font(.caption)
                        .foregroundStyle(palette.subtext0)
                }
            }
            .tint(palette.mauve)
            .padding()
            .background(palette.mantle)

            Divider().overlay(palette.surface0)

            Toggle(isOn: $importProjectsAsSkills) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Import projects as skills")
                        .foregroundStyle(palette.text)
                    Text("Turns Claude projects into Nexus skills.")
                        .font(.caption)
                        .foregroundStyle(palette.subtext0)
                }
            }
            .tint(palette.mauve)
            .padding()
            .background(palette.mantle)
        }
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private var actionSection: some View {
        Button {
            showFileImporter = true
        } label: {
            Label("Choose export file…", systemImage: "folder")
                .frame(maxWidth: .infinity)
                .padding(.vertical, 14)
        }
        .buttonStyle(.borderedProminent)
        .tint(palette.mauve)
        .disabled(isWorking || isExtracting)
    }

    private var progressSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !statusMessage.isEmpty {
                Text(statusMessage)
                    .font(.subheadline)
                    .foregroundStyle(palette.subtext0)
            }
            ProgressView(value: progress)
                .tint(palette.mauve)
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.mantle)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func summarySection(_ summary: ImportSummary) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Import complete")
                .font(.headline)
                .foregroundStyle(palette.text)
            summaryRow("Conversations", value: summary.conversationsImported, skipped: summary.conversationsSkipped)
            summaryRow("Messages", value: summary.messagesImported)
            summaryRow("Memories", value: summary.memoriesImported)
            summaryRow("Skills", value: summary.skillsImported)
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.mantle)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func summaryRow(_ title: String, value: Int, skipped: Int = 0) -> some View {
        HStack {
            Text(title)
                .foregroundStyle(palette.subtext0)
            Spacer()
            if skipped > 0 {
                Text("\(value) (\(skipped) skipped)")
                    .foregroundStyle(palette.text)
            } else {
                Text("\(value)")
                    .foregroundStyle(palette.text)
            }
        }
        .font(.subheadline)
    }

    private var extractButtonSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Optional")
                .font(.caption)
                .foregroundStyle(palette.subtext0)
            Button {
                runMemoryExtraction()
            } label: {
                Label("Learn about me from these chats", systemImage: "sparkles")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
            }
            .buttonStyle(.bordered)
            .tint(palette.teal)
            .disabled(isWorking || isExtracting || baseURL == nil)
            if baseURL == nil {
                Text("Set your Ollama server URL in Settings first.")
                    .font(.caption)
                    .foregroundStyle(palette.peach)
            }
        }
    }

    private var memoryCandidatesSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Suggested memories")
                .font(.headline)
                .foregroundStyle(palette.text)
            Text("Select facts to save to Memory. Nexus will use them in future chats.")
                .font(.caption)
                .foregroundStyle(palette.subtext0)

            ForEach(memoryCandidates, id: \.self) { fact in
                Button {
                    toggleMemorySelection(fact)
                } label: {
                    HStack(alignment: .top, spacing: 12) {
                        Image(systemName: selectedMemories.contains(fact) ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(selectedMemories.contains(fact) ? palette.green : palette.overlay1)
                        Text(fact)
                            .multilineTextAlignment(.leading)
                            .foregroundStyle(palette.text)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 6)
                }
                .buttonStyle(.plain)
            }

            Button {
                saveSelectedMemories()
            } label: {
                Label("Save selected to Memory", systemImage: "brain")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent)
            .tint(palette.green)
            .disabled(selectedMemories.isEmpty)
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.mantle)
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    // MARK: - Actions

    private func handleFileImport(_ result: Result<[URL], Error>) {
        switch result {
        case let .failure(error):
            errorMessage = error.localizedDescription
        case let .success(urls):
            guard let url = urls.first else { return }
            importExport(from: url)
        }
    }

    private func importExport(from url: URL) {
        errorMessage = nil
        summary = nil
        memoryCandidates = []
        selectedMemories = []
        isWorking = true
        progress = 0
        statusMessage = "Reading file…"

        let fileName = url.lastPathComponent
        let accessed = url.startAccessingSecurityScopedResource()

        Task {
            defer {
                if accessed { url.stopAccessingSecurityScopedResource() }
            }

            let fileData: Data
            do {
                fileData = try Data(contentsOf: url)
            } catch {
                await MainActor.run {
                    isWorking = false
                    errorMessage = error.localizedDescription
                }
                return
            }

            let export: ClaudeExport
            do {
                export = try await Task.detached {
                    try ClaudeImporter.parse(fileData: fileData, fileName: fileName)
                }.value
            } catch {
                await MainActor.run {
                    isWorking = false
                    errorMessage = error.localizedDescription
                }
                return
            }

            await MainActor.run { statusMessage = "Saving \(export.conversations.count) conversations…" }

            let importSummary = await ClaudeImporter.save(
                export,
                into: modelContext,
                importMemories: importMemories,
                importProjectsAsSkills: importProjectsAsSkills,
                progress: { value in
                    Task { @MainActor in
                        progress = value
                    }
                }
            )

            await MainActor.run {
                isWorking = false
                progress = 1
                statusMessage = ""
                summary = importSummary
            }
        }
    }

    private func runMemoryExtraction() {
        guard let baseURL else {
            errorMessage = "Ollama server URL is not configured."
            return
        }

        errorMessage = nil
        isExtracting = true
        progress = 0
        statusMessage = "Analyzing imported chats…"

        let client = OllamaClient(baseURL: baseURL)
        let model = AppSettings.shared.defaultModel

        Task {
            let facts = await ClaudeImporter.extractMemories(
                from: modelContext,
                client: client,
                model: model,
                progress: { value in
                    Task { @MainActor in
                        progress = value
                    }
                }
            )

            await MainActor.run {
                isExtracting = false
                statusMessage = ""
                memoryCandidates = facts
                selectedMemories = Set(facts)
                if facts.isEmpty {
                    errorMessage = "No new facts were suggested. Try again after importing more chats."
                }
            }
        }
    }

    private func toggleMemorySelection(_ fact: String) {
        if selectedMemories.contains(fact) {
            selectedMemories.remove(fact)
        } else {
            selectedMemories.insert(fact)
        }
    }

    private func saveSelectedMemories() {
        let existing: Set<String> = {
            let descriptor = FetchDescriptor<MemoryItem>()
            let items = (try? modelContext.fetch(descriptor)) ?? []
            return Set(items.map { $0.content.lowercased() })
        }()

        var saved = 0
        for fact in selectedMemories {
            let key = fact.lowercased()
            guard !existing.contains(key) else { continue }
            modelContext.insert(MemoryItem(content: fact))
            saved += 1
        }
        try? modelContext.save()

        if saved > 0 {
            statusMessage = "Saved \(saved) memories."
            memoryCandidates.removeAll { selectedMemories.contains($0) }
            selectedMemories = []
        }
    }
}