import SwiftUI
import SwiftData

struct MCPHubImportView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Query(sort: \MCPServer.createdAt) private var existingServers: [MCPServer]

    let onChange: () -> Void

    private static let defaultHubBase = "http://100.90.171.127:8096"

    @State private var hubBase = MCPHubImportView.defaultHubBase
    @State private var token = ""
    @State private var discovering = false
    @State private var discoverError: String?
    @State private var discovered: [PluginTools.DiscoveredHubServer] = []
    @State private var selectedNames: Set<String> = []
    @State private var importing = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Hub base URL", text: $hubBase)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                    SecureField("Hub token", text: $token)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .foregroundStyle(palette.text)
                } header: {
                    Text("MCP hub").foregroundStyle(palette.overlay2)
                } footer: {
                    Text("Uses GET /status on the hub, then falls back to probing known server names.")
                        .foregroundStyle(palette.overlay1)
                }
                .listRowBackground(palette.mantle)

                Section {
                    Button {
                        Task { await runDiscover() }
                    } label: {
                        HStack {
                            Label("Discover servers", systemImage: "antenna.radiowaves.left.and.right")
                            Spacer()
                            if discovering { ProgressView() }
                        }
                    }
                    .disabled(discovering || hubBase.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if let discoverError {
                        Text(discoverError)
                            .font(.footnote)
                            .foregroundStyle(palette.red)
                    }
                }
                .listRowBackground(palette.mantle)

                if !discovered.isEmpty {
                    Section {
                        ForEach(discovered) { server in
                            Button {
                                toggleSelection(server.name)
                            } label: {
                                HStack {
                                    Text(server.name)
                                        .foregroundStyle(palette.text)
                                    Spacer()
                                    if selectedNames.contains(server.name) {
                                        Image(systemName: "checkmark")
                                            .foregroundStyle(palette.mauve)
                                    }
                                }
                            }
                            .listRowBackground(palette.mantle)
                        }
                    } header: {
                        Text("Servers to import").foregroundStyle(palette.overlay2)
                    } footer: {
                        Text("Skips entries whose MCP URL is already in your plugin list.")
                            .foregroundStyle(palette.overlay1)
                    }
                }
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .foregroundStyle(palette.text)
            .navigationTitle("Import from MCP hub")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Import") { importSelected() }
                        .disabled(importing || selectedNames.isEmpty)
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    private func toggleSelection(_ name: String) {
        if selectedNames.contains(name) {
            selectedNames.remove(name)
        } else {
            selectedNames.insert(name)
        }
    }

    private func runDiscover() async {
        discovering = true
        discoverError = nil
        defer { discovering = false }

        do {
            let list = try await PluginTools.discoverHubServers(
                baseURL: hubBase,
                token: token.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            discovered = list
            selectedNames = Set(list.map(\.name))
            if list.isEmpty {
                discoverError = "No MCP servers were found on this hub."
            }
        } catch {
            discoverError = PluginTools.displayErrorMessage(error.localizedDescription)
        }
    }

    private func importSelected() {
        importing = true
        defer { importing = false }

        let existingURLs = Set(existingServers.map {
            $0.url.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        })
        let hubToken = token.trimmingCharacters(in: .whitespacesAndNewlines)

        for server in discovered where selectedNames.contains(server.name) {
            let normalized = server.url.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !existingURLs.contains(normalized.lowercased()) else { continue }
            let created = MCPServer(name: server.name, url: normalized, authToken: hubToken)
            modelContext.insert(created)
        }
        try? modelContext.save()
        PluginTools.shared.invalidate()
        onChange()
        dismiss()
    }
}