import SwiftUI
import SwiftData
import UniformTypeIdentifiers

struct SkillsView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Query(sort: \Skill.name) private var skills: [Skill]

    @State private var editingSkill: Skill?
    @State private var showingEditor = false
    @State private var showImporter = false
    @State private var importError: String?

    private static let importTypes: [UTType] = {
        var types: [UTType] = [.plainText, .text]
        if let md = UTType(filenameExtension: "md") {
            types.append(md)
        }
        return types
    }()

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text("Skills are extra instructions Nexus loads when a task matches — similar to Claude’s SKILL.md format. Enable skills here; the model calls use_skill before following them.")
                        .font(.subheadline)
                        .foregroundStyle(palette.subtext0)
                        .listRowBackground(palette.crust)
                }

                if skills.isEmpty {
                    Section {
                        ContentUnavailableView(
                            "No skills",
                            systemImage: "sparkles",
                            description: Text("Add a skill or import SKILL.md files.")
                        )
                        .listRowBackground(palette.mantle)
                    }
                } else {
                    Section {
                        ForEach(skills) { skill in
                            SkillRow(skill: skill) {
                                editingSkill = skill
                                showingEditor = true
                            }
                            .listRowBackground(palette.mantle)
                        }
                        .onDelete(perform: delete)
                    }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .navigationTitle("Skills")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        Button("New skill") { createNewSkill() }
                        Button("Import SKILL.md…") { showImporter = true }
                    } label: {
                        Image(systemName: "plus")
                    }
                    .accessibilityLabel("Add skill")
                }
            }
            .task {
                SkillTools.seedBuiltInsIfNeeded(context: modelContext)
            }
            .sheet(isPresented: $showingEditor) {
                if let skill = editingSkill {
                    SkillEditorView(skill: skill)
                }
            }
            .fileImporter(
                isPresented: $showImporter,
                allowedContentTypes: Self.importTypes,
                allowsMultipleSelection: true
            ) { result in
                importFiles(result)
            }
            .alert("Import failed", isPresented: Binding(
                get: { importError != nil },
                set: { if !$0 { importError = nil } }
            )) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(importError ?? "")
            }
        }
    }

    private func createNewSkill() {
        let skill = Skill(name: "new-skill", summary: "", instructions: "# New skill\n\nDescribe what to do.")
        modelContext.insert(skill)
        try? modelContext.save()
        editingSkill = skill
        showingEditor = true
    }

    private func delete(at offsets: IndexSet) {
        for index in offsets {
            modelContext.delete(skills[index])
        }
        try? modelContext.save()
    }

    private func importFiles(_ result: Result<[URL], Error>) {
        switch result {
        case let .failure(error):
            importError = error.localizedDescription
        case let .success(urls):
            var imported = 0
            for url in urls {
                let accessed = url.startAccessingSecurityScopedResource()
                defer {
                    if accessed { url.stopAccessingSecurityScopedResource() }
                }
                guard let data = try? Data(contentsOf: url),
                      let text = String(data: data, encoding: .utf8) else {
                    continue
                }
                let fallback = url.deletingPathExtension().lastPathComponent
                let parsed = SkillTools.parseSkillMarkdown(text, fallbackName: fallback)
                let skill = Skill(name: parsed.name, summary: parsed.summary, instructions: parsed.instructions)
                modelContext.insert(skill)
                imported += 1
            }
            if imported > 0 {
                try? modelContext.save()
            } else {
                importError = "No readable SKILL.md files were imported."
            }
        }
    }
}

// MARK: - Row

private struct SkillRow: View {
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Bindable var skill: Skill
    let onEdit: () -> Void

    var body: some View {
        Button(action: onEdit) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Text(skill.name)
                            .font(.headline)
                            .foregroundStyle(palette.text)
                        if skill.isBuiltIn {
                            Text("Built-in")
                                .font(.caption2)
                                .foregroundStyle(palette.overlay2)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(palette.surface0)
                                .clipShape(Capsule())
                        }
                    }
                    if !skill.summary.isEmpty {
                        Text(skill.summary)
                            .font(.subheadline)
                            .foregroundStyle(palette.subtext0)
                            .lineLimit(2)
                    }
                }
                Spacer(minLength: 8)
                Toggle("", isOn: $skill.isEnabled)
                    .labelsHidden()
                    .tint(palette.mauve)
                    .onChange(of: skill.isEnabled) { _, _ in
                        try? modelContext.save()
                    }
            }
            .padding(.vertical, 4)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Editor

struct SkillEditorView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Bindable var skill: Skill

    @State private var name: String = ""
    @State private var summary: String = ""
    @State private var instructions: String = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Name (slug)", text: $name)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                    TextField("When to use", text: $summary)
                        .foregroundStyle(palette.text)
                } header: {
                    Text("Skill").foregroundStyle(palette.overlay2)
                }
                .listRowBackground(palette.mantle)

                Section {
                    TextEditor(text: $instructions)
                        .font(.system(.body, design: .monospaced))
                        .foregroundStyle(palette.text)
                        .frame(minHeight: 280)
                } header: {
                    Text("Instructions (Markdown)").foregroundStyle(palette.overlay2)
                }
                .listRowBackground(palette.mantle)
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .navigationTitle("Edit skill")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save() }
                        .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onAppear {
                name = skill.name
                summary = skill.summary
                instructions = skill.instructions
            }
        }
    }

    private func save() {
        let trimmedName = SkillTools.slugify(name)
        skill.name = trimmedName.isEmpty ? "skill" : trimmedName
        skill.summary = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        skill.instructions = instructions
        try? modelContext.save()
        dismiss()
    }
}