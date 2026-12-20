import SwiftUI
import SwiftData

struct PluginsView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Query(sort: \MCPServer.createdAt) private var servers: [MCPServer]

    @State private var showEditor = false
    @State private var showHubImport = false
    @State private var editingServer: MCPServer?
    @State private var statusByID: [UUID: ServerRowStatus] = [:]

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text("Plugins are MCP servers reachable from your phone, e.g. over Tailscale. Nexus can call their tools.")
                        .font(.subheadline)
                        .foregroundStyle(palette.subtext0)
                        .listRowBackground(palette.mantle)
                }

                if servers.isEmpty {
                    Section {
                        VStack(spacing: 8) {
                            Image(systemName: "puzzlepiece.extension")
                                .font(.system(size: 32))
                                .foregroundStyle(palette.overlay1)
                            Text("No plugins yet")
                                .font(.headline)
                                .foregroundStyle(palette.text)
                            Text("Add an MCP server URL to expose its tools in chat.")
                                .font(.footnote)
                                .foregroundStyle(palette.subtext0)
                                .multilineTextAlignment(.center)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .listRowBackground(palette.mantle)
                    }
                } else {
                    Section {
                        ForEach(servers) { server in
                            Button {
                                editingServer = server
                                showEditor = true
                            } label: {
                                ServerRow(server: server, status: statusByID[server.id] ?? .unknown)
                            }
                            .buttonStyle(.plain)
                            .listRowBackground(palette.mantle)
                        }
                        .onDelete(perform: deleteServers)
                    }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .navigationTitle("Plugins")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
                ToolbarItem(placement: .primaryAction) {
                    Menu {
                        Button {
                            editingServer = nil
                            showEditor = true
                        } label: {
                            Label("Add plugin", systemImage: "plus")
                        }
                        Button {
                            showHubImport = true
                        } label: {
                            Label("Import from MCP hub", systemImage: "arrow.down.circle")
                        }
                    } label: {
                        Image(systemName: "plus")
                    }
                    .accessibilityLabel("Add or import plugin servers")
                }
            }
            .sheet(isPresented: $showEditor) {
                PluginServerEditor(
                    server: editingServer,
                    onChange: {
                        PluginTools.shared.invalidate()
                        Task { await refreshAllStatuses() }
                    }
                )
                .environment(\.palette, palette)
            }
            .sheet(isPresented: $showHubImport) {
                MCPHubImportView(onChange: {
                    Task { await refreshAllStatuses() }
                })
                .environment(\.palette, palette)
            }
            .task(id: servers.map(\.id)) {
                await refreshAllStatuses()
            }
            .onChange(of: servers.map(\.id)) { _, _ in
                PluginTools.shared.invalidate()
            }
        }
    }

    private func deleteServers(at offsets: IndexSet) {
        for index in offsets {
            modelContext.delete(servers[index])
        }
        try? modelContext.save()
        PluginTools.shared.invalidate()
        Task { await refreshAllStatuses() }
    }

    private func refreshAllStatuses() async {
        var next: [UUID: ServerRowStatus] = [:]
        for server in servers where server.isEnabled {
            let cached = PluginTools.shared.status(for: server)
            if let count = cached.toolCount {
                next[server.id] = .ready(count)
            } else if let error = cached.error {
                next[server.id] = .error(PluginTools.displayErrorMessage(error))
            } else {
                do {
                    let tools = try await PluginTools.shared.refresh(server: server)
                    next[server.id] = .ready(tools.count)
                } catch {
                    next[server.id] = .error(PluginTools.shared.displayError(error))
                }
            }
        }
        for server in servers where !server.isEnabled {
            next[server.id] = .disabled
        }
        statusByID = next
    }
}

// MARK: - Row status

private enum ServerRowStatus: Equatable {
    case unknown
    case ready(Int)
    case error(String)
    case disabled
}

private struct ServerRow: View {
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Bindable var server: MCPServer
    let status: ServerRowStatus

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(server.name.isEmpty ? "Unnamed server" : server.name)
                    .font(.headline)
                    .foregroundStyle(palette.text)
                Spacer()
                Toggle("", isOn: $server.isEnabled)
                    .labelsHidden()
                    .tint(palette.mauve)
                    .onChange(of: server.isEnabled) { _, _ in
                        try? modelContext.save()
                        PluginTools.shared.invalidate()
                    }
            }
            Text(server.url)
                .font(.caption)
                .foregroundStyle(palette.subtext0)
                .lineLimit(2)
            statusLine
        }
        .padding(.vertical, 4)
    }

    @ViewBuilder
    private var statusLine: some View {
        switch status {
        case .unknown:
            Text("Tap + to test or send a message to discover tools.")
                .font(.caption2)
                .foregroundStyle(palette.overlay1)
        case let .ready(count):
            Label("\(count) tool\(count == 1 ? "" : "s")", systemImage: "wrench.and.screwdriver")
                .font(.caption2)
                .foregroundStyle(palette.green)
        case let .error(message):
            Label(message, systemImage: "exclamationmark.triangle")
                .font(.caption)
                .foregroundStyle(palette.red)
                .lineLimit(4)
        case .disabled:
            Text("Disabled")
                .font(.caption2)
                .foregroundStyle(palette.overlay1)
        }
    }
}

// MARK: - Add / edit form

private struct PluginServerEditor: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext

    let server: MCPServer?
    let onChange: () -> Void

    @State private var name = ""
    @State private var url = ""
    @State private var token = ""
    @State private var testing = false
    @State private var testTools: [String]?
    @State private var testError: String?

    private var urlValidation: PluginTools.MCPURLValidation {
        PluginTools.validateMCPURL(url)
    }

    private var urlFieldError: String? {
        switch urlValidation {
        case .packageName:
            return PluginTools.packageNameHint
        case let .invalid(message):
            return message
        case .valid:
            return nil
        }
    }

    private var canUseURL: Bool {
        urlValidation.isValid
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Name", text: $name)
                        .foregroundStyle(palette.text)
                    TextField("https://host:port/mcp", text: $url)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                    if let urlFieldError {
                        Text(urlFieldError)
                            .font(.footnote)
                            .foregroundStyle(palette.red)
                    }
                    SecureField("Bearer token (optional)", text: $token)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                } header: {
                    Text("MCP server").foregroundStyle(palette.overlay2)
                } footer: {
                    Text("Use a Tailscale IP or MagicDNS URL for servers on your tailnet.")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                Section {
                    Button {
                        Task { await testConnection() }
                    } label: {
                        HStack {
                            Label("Test connection", systemImage: "antenna.radiowaves.left.and.right")
                            Spacer()
                            if testing { ProgressView() }
                        }
                    }
                    .disabled(testing || !canUseURL)

                    if let testError {
                        Label(testError, systemImage: "xmark.octagon.fill")
                            .foregroundStyle(palette.red)
                            .font(.footnote)
                    } else if let testTools {
                        if testTools.isEmpty {
                            Text("Connected, but no tools were advertised.")
                                .font(.footnote)
                                .foregroundStyle(palette.subtext0)
                        } else {
                            Text("Discovered \(testTools.count) tool\(testTools.count == 1 ? "" : "s"):")
                                .font(.footnote)
                                .foregroundStyle(palette.subtext0)
                            ForEach(testTools, id: \.self) { tool in
                                Text(tool)
                                    .font(.caption)
                                    .foregroundStyle(palette.text)
                            }
                        }
                    }
                }
                .listRowBackground(palette.mantle)
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .foregroundStyle(palette.text)
            .navigationTitle(server == nil ? "Add plugin" : "Edit plugin")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save() }
                        .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !canUseURL)
                }
            }
            .onAppear(perform: loadFields)
        }
        .preferredColorScheme(.dark)
    }

    private func loadFields() {
        guard let server else { return }
        name = server.name
        url = server.url
        token = server.authToken
    }

    private func save() {
        let trimmedName = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard case let .valid(normalized) = urlValidation, !trimmedName.isEmpty else { return }

        if let server {
            server.name = trimmedName
            server.url = normalized
            server.authToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        } else {
            let created = MCPServer(name: trimmedName, url: normalized, authToken: token.trimmingCharacters(in: .whitespacesAndNewlines))
            modelContext.insert(created)
        }
        try? modelContext.save()
        onChange()
        dismiss()
    }

    private func testConnection() async {
        testing = true
        testTools = nil
        testError = nil
        defer { testing = false }

        guard case let .valid(normalized) = urlValidation else { return }
        let draft = MCPServer(
            name: name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "Test" : name,
            url: normalized,
            authToken: token
        )
        do {
            let tools = try await PluginTools.shared.refresh(server: draft)
            testTools = tools.map(\.name).sorted()
            onChange()
        } catch {
            testError = PluginTools.shared.displayError(error)
        }
    }
}