import Foundation
import SwiftData

@MainActor
final class PluginTools {
    static let shared = PluginTools()

    private struct Route: Sendable {
        let serverID: UUID
        let serverName: String
        let toolName: String
    }

    private struct CacheEntry {
        let tools: [MCPToolInfo]?
        let error: String?
        let fetchedAt: Date
    }

    private var toolCache: [String: CacheEntry] = [:]
    private var clients: [String: MCPClient] = [:]
    private var routes: [String: Route] = [:]
    private let cacheTTL: TimeInterval = 5 * 60
    private let failureCacheTTL: TimeInterval = 2 * 60
    private let listTimeout: TimeInterval = 10
    private let callTimeout: TimeInterval = 45

    private init() {}

    func definitions(context: ModelContext) async -> [OllamaTool] {
        let servers = fetchEnabledServers(context: context)
        var definitions: [OllamaTool] = []
        routes = [:]

        let snapshots = servers.map {
            ServerSnapshot(id: $0.id, name: $0.name, url: $0.url, authToken: $0.authToken)
        }

        await withTaskGroup(of: (ServerSnapshot, Result<[MCPToolInfo], Error>).self) { group in
            for snapshot in snapshots {
                switch cacheState(forKey: cacheKey(id: snapshot.id, url: snapshot.url)) {
                case let .tools(cached):
                    group.addTask { (snapshot, .success(cached)) }
                    continue
                case .failedCached:
                    continue
                case .miss:
                    break
                }
                group.addTask { [listTimeout] in
                    let result = await Self.fetchTools(snapshot: snapshot, timeout: listTimeout)
                    return (snapshot, result)
                }
            }
            for await (snapshot, result) in group {
                switch result {
                case let .success(tools):
                    cacheSuccess(id: snapshot.id, url: snapshot.url, tools: tools)
                    for tool in tools {
                        let ollamaName = Self.ollamaToolName(slug: Self.serverSlug(snapshot.name), toolName: tool.name)
                        let description = Self.ollamaDescription(serverName: snapshot.name, toolDescription: tool.description)
                        let parameters = Self.normalizedSchema(tool.inputSchema)
                        definitions.append(OllamaTool(name: ollamaName, description: description, parameters: parameters))
                        routes[ollamaName] = Route(serverID: snapshot.id, serverName: snapshot.name, toolName: tool.name)
                    }
                case let .failure(error):
                    cacheFailure(id: snapshot.id, url: snapshot.url, error: Self.displayErrorMessage(error.localizedDescription))
                }
            }
        }

        return definitions
    }

    func handles(_ name: String) -> Bool {
        if routes[name] != nil { return true }
        guard let range = name.range(of: "__") else { return false }
        return !name[..<range.lowerBound].isEmpty && !name[range.upperBound...].isEmpty
    }

    func execute(name: String, arguments: [String: JSONValue], context: ModelContext) async -> ToolOutcome {
        guard let route = routes[name] ?? resolveRoute(name: name, context: context) else {
            return ("Unknown plugin tool \"\(name)\".", "Unknown plugin tool")
        }

        guard let server = fetchServer(id: route.serverID, context: context) else {
            return ("Plugin server is no longer configured.", "Plugin tool failed")
        }

        do {
            let client = client(for: server)
            let result = try await withCallTimeout(seconds: callTimeout) {
                try await client.callTool(name: route.toolName, arguments: arguments)
            }
            let truncated = Self.truncate(result, limit: 6000)
            let activity = "Used \(route.toolName) (\(route.serverName))"
            return (truncated, activity)
        } catch {
            return ("Plugin error: \(error.localizedDescription)", "Used \(route.toolName) (\(route.serverName))")
        }
    }

    func refresh(server: MCPServer) async throws -> [MCPToolInfo] {
        invalidateServerCache(server)
        let client = client(for: server)
        let tools = try await withListTimeout { try await client.listTools() }
        cacheSuccess(server: server, tools: tools)
        return tools
    }

    func invalidate() {
        toolCache.removeAll()
        clients.removeAll()
        routes.removeAll()
    }

    // MARK: - URL validation (add/edit server form)

    enum MCPURLValidation: Equatable {
        case valid(normalized: String)
        case packageName
        case invalid(message: String)

        var isValid: Bool {
            if case .valid = self { return true }
            return false
        }
    }

    static let packageNameHint =
        "That is a package name. iPhone apps can't run packages, so Nexus connects to MCP servers by URL. "
        + "Add the package to your MCP hub (servers.json on netcup) and use "
        + "http://100.90.171.127:8096/servers/<name>/mcp."

    static func normalizeMCPURLInput(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return trimmed }
        if trimmed.contains("://") { return trimmed }
        if looksLikeHostPortOrPath(trimmed) {
            return "http://\(trimmed)"
        }
        return trimmed
    }

    static func validateMCPURL(_ raw: String) -> MCPURLValidation {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return .invalid(message: "Enter an http or https URL with a host.")
        }
        if isLikelyPackageName(trimmed) {
            return .packageName
        }
        let normalized = normalizeMCPURLInput(trimmed)
        guard isHTTPURLWithHost(normalized) else {
            return .invalid(message: "Enter an http or https URL with a host, for example https://host:port/mcp.")
        }
        return .valid(normalized: normalized)
    }

    static func displayErrorMessage(_ message: String) -> String {
        var text = message.replacingOccurrences(of: "—", with: "-")
        let lower = text.lowercased()
        if lower.contains("unauthorized") || lower.contains("http 401") || text.contains("401") {
            if !lower.contains("check the token") {
                text += " Check the token."
            }
        } else if lower.contains("can't reach")
            || lower.contains("unreachable")
            || lower.contains("could not connect")
            || lower.contains("network connection")
            || lower.contains("timed out")
            || lower.contains("took too long") {
            if !lower.contains("tailscale") {
                text += " Is Tailscale on?"
            }
        }
        return text
    }

    func displayError(_ error: Error) -> String {
        Self.displayErrorMessage(error.localizedDescription)
    }

    // MARK: - MCP hub discovery

    struct DiscoveredHubServer: Identifiable, Hashable, Sendable {
        let name: String
        let url: String
        var id: String { name }
    }

    static func discoverHubServers(baseURL: String, token: String) async throws -> [DiscoveredHubServer] {
        let base = normalizeHubBase(baseURL)
        guard let statusURL = URL(string: "\(base)/status") else {
            throw MCPError.invalidURL
        }

        var names = try await fetchHubServerNames(statusURL: statusURL, token: token)
        if names.isEmpty {
            names = await probeBuiltinHubServers(base: base, token: token)
        }
        return names.sorted().map { name in
            DiscoveredHubServer(name: name, url: "\(base)/servers/\(name)/mcp")
        }
    }

    func status(for server: MCPServer) -> (toolCount: Int?, error: String?) {
        let key = cacheKey(server)
        guard let entry = toolCache[key] else { return (nil, nil) }
        let age = Date().timeIntervalSince(entry.fetchedAt)
        if let error = entry.error {
            if age > failureCacheTTL { return (nil, nil) }
            return (nil, error)
        }
        if age > cacheTTL { return (nil, nil) }
        return (entry.tools?.count, nil)
    }

    // MARK: - Private

    private func fetchEnabledServers(context: ModelContext) -> [MCPServer] {
        let descriptor = FetchDescriptor<MCPServer>(sortBy: [SortDescriptor(\.createdAt)])
        guard let all = try? context.fetch(descriptor) else { return [] }
        return all.filter(\.isEnabled)
    }

    private func fetchServer(id: UUID, context: ModelContext) -> MCPServer? {
        let descriptor = FetchDescriptor<MCPServer>(predicate: #Predicate { $0.id == id })
        return try? context.fetch(descriptor).first
    }

    private func resolveRoute(name: String, context: ModelContext) -> Route? {
        guard let sep = name.range(of: "__") else { return nil }
        let slug = String(name[..<sep.lowerBound])
        let toolName = String(name[sep.upperBound...])
        let servers = fetchEnabledServers(context: context)
        guard let server = servers.first(where: { Self.serverSlug($0.name) == slug }) else { return nil }
        let route = Route(serverID: server.id, serverName: server.name, toolName: toolName)
        routes[name] = route
        return route
    }

    private func client(for server: MCPServer) -> MCPClient {
        let key = clientKey(server)
        if let existing = clients[key] { return existing }
        let url = URL(string: server.url.trimmingCharacters(in: .whitespacesAndNewlines)) ?? URL(fileURLWithPath: "/")
        let token = server.authToken.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let client = MCPClient(endpoint: url, authToken: token)
        clients[key] = client
        return client
    }

    private func cacheKey(_ server: MCPServer) -> String {
        cacheKey(id: server.id, url: server.url)
    }

    private func cacheKey(id: UUID, url: String) -> String {
        "\(id.uuidString)|\(url)"
    }

    private enum ToolCacheState {
        case tools([MCPToolInfo])
        case failedCached
        case miss
    }

    private func cacheState(forKey key: String) -> ToolCacheState {
        guard let entry = toolCache[key] else { return .miss }
        let age = Date().timeIntervalSince(entry.fetchedAt)
        if let tools = entry.tools {
            if age <= cacheTTL { return .tools(tools) }
            return .miss
        }
        if entry.error != nil {
            if age <= failureCacheTTL { return .failedCached }
            return .miss
        }
        return .miss
    }

    private func clientKey(_ server: MCPServer) -> String {
        "\(server.id.uuidString)|\(server.url)|\(server.authToken)"
    }

    private func cacheSuccess(server: MCPServer, tools: [MCPToolInfo]) {
        cacheSuccess(id: server.id, url: server.url, tools: tools)
    }

    private func cacheSuccess(id: UUID, url: String, tools: [MCPToolInfo]) {
        toolCache[cacheKey(id: id, url: url)] = CacheEntry(tools: tools, error: nil, fetchedAt: Date())
    }

    private func cacheFailure(server: MCPServer, error: String) {
        cacheFailure(id: server.id, url: server.url, error: error)
    }

    private func cacheFailure(id: UUID, url: String, error: String) {
        toolCache[cacheKey(id: id, url: url)] = CacheEntry(tools: nil, error: error, fetchedAt: Date())
    }

    private func invalidateServerCache(_ server: MCPServer) {
        toolCache.removeValue(forKey: cacheKey(server))
        clients.removeValue(forKey: clientKey(server))
    }

    private struct ServerSnapshot: Sendable {
        let id: UUID
        let name: String
        let url: String
        let authToken: String
    }

    private static func fetchTools(snapshot: ServerSnapshot, timeout: TimeInterval) async -> Result<[MCPToolInfo], Error> {
        guard let url = URL(string: snapshot.url.trimmingCharacters(in: .whitespacesAndNewlines)),
              let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme) else {
            return .failure(MCPError.invalidURL)
        }
        let token = snapshot.authToken.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let client = MCPClient(endpoint: url, authToken: token)
        do {
            let tools = try await withListTimeout(seconds: timeout) {
                try await client.listTools()
            }
            return .success(tools)
        } catch {
            return .failure(error)
        }
    }

    nonisolated private static func withListTimeout<T: Sendable>(
        seconds: TimeInterval,
        operation: @escaping @Sendable () async throws -> T
    ) async throws -> T {
        try await withThrowingTaskGroup(of: T.self) { group in
            group.addTask { try await operation() }
            group.addTask {
                try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
                throw MCPError.timeout
            }
            defer { group.cancelAll() }
            guard let value = try await group.next() else { throw MCPError.timeout }
            return value
        }
    }

    nonisolated private static func serverSlug(_ name: String) -> String {
        let mapped = name.lowercased().map { char -> Character in
            if char.isLetter || char.isNumber || char == "_" { return char }
            return "_"
        }
        var slug = String(mapped)
        while slug.contains("__") { slug = slug.replacingOccurrences(of: "__", with: "_") }
        slug = slug.trimmingCharacters(in: CharacterSet(charactersIn: "_"))
        if slug.isEmpty { slug = "server" }
        return String(slug.prefix(20))
    }

    nonisolated private static func ollamaToolName(slug: String, toolName: String) -> String {
        let prefix = "\(slug)__"
        let remaining = 64 - prefix.count
        guard remaining > 0 else { return String(prefix.prefix(64)) }
        let trimmed = toolName.count > remaining ? String(toolName.prefix(remaining)) : toolName
        return prefix + trimmed
    }

    nonisolated private static func ollamaDescription(serverName: String, toolDescription: String) -> String {
        let base = toolDescription.isEmpty ? "[\(serverName)] MCP tool" : "[\(serverName)] \(toolDescription)"
        return base.count > 1024 ? String(base.prefix(1024)) : base
    }

    nonisolated private static func normalizedSchema(_ schema: JSONValue) -> JSONValue {
        switch schema {
        case .object:
            return schema
        default:
            return ToolSchema.object([:])
        }
    }

    nonisolated private static func truncate(_ text: String, limit: Int) -> String {
        guard text.count > limit else { return text }
        return String(text.prefix(limit)) + "…"
    }

    private func withListTimeout<T: Sendable>(_ operation: @escaping @Sendable () async throws -> T) async throws -> T {
        try await Self.withListTimeout(seconds: listTimeout, operation: operation)
    }

    private func withCallTimeout<T: Sendable>(
        seconds: TimeInterval,
        operation: @escaping @Sendable () async throws -> T
    ) async throws -> T {
        try await Self.withListTimeout(seconds: seconds, operation: operation)
    }

    nonisolated private static func isLikelyPackageName(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.hasPrefix("@") { return true }
        if !t.contains("://") {
            if t == "server-memory" { return true }
            if t.hasPrefix("mcp-server-") { return true }
            if !looksLikeHostPortOrPath(t) { return true }
        }
        return false
    }

    nonisolated private static func looksLikeHostPortOrPath(_ text: String) -> Bool {
        if text.contains("/") { return true }
        if text.contains(":") { return true }
        if text.contains(".") { return true }
        if text.lowercased().hasPrefix("localhost") { return true }
        return false
    }

    nonisolated private static func isHTTPURLWithHost(_ string: String) -> Bool {
        guard let url = URL(string: string),
              let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme),
              let host = url.host,
              !host.isEmpty else { return false }
        return true
    }

    nonisolated private static func normalizeHubBase(_ raw: String) -> String {
        var base = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if !base.contains("://"), looksLikeHostPortOrPath(base) {
            base = "http://\(base)"
        }
        while base.hasSuffix("/") { base.removeLast() }
        return base
    }

    nonisolated private static func fetchHubServerNames(statusURL: URL, token: String) async throws -> [String] {
        var request = URLRequest(url: statusURL)
        request.httpMethod = "GET"
        request.timeoutInterval = 15
        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedToken.isEmpty {
            request.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        if let http = response as? HTTPURLResponse, http.statusCode == 401 {
            throw MCPError.unauthorized
        }
        guard !data.isEmpty,
              let json = try? JSONSerialization.jsonObject(with: data) else { return [] }
        let names = parseHubServerNames(from: json)
        return Array(names)
    }

    nonisolated private static func parseHubServerNames(from json: Any) -> Set<String> {
        var names = Set<String>()
        guard let root = json as? [String: Any] else { return names }
        let keys = ["server_instances", "servers", "named_servers"]  // mcp-proxy v0.15 reports server_instances
        for key in keys {
            if let dict = root[key] as? [String: Any] {
                names.formUnion(dict.keys.filter { !$0.isEmpty })
            }
            if let array = root[key] as? [Any] {
                names.formUnion(namesFromHubJSONArray(array))
            }
        }
        return names
    }

    nonisolated private static func namesFromHubJSONArray(_ array: [Any]) -> [String] {
        var out: [String] = []
        for element in array {
            if let name = element as? String, !name.isEmpty {
                out.append(name)
            } else if let obj = element as? [String: Any], let name = obj["name"] as? String, !name.isEmpty {
                out.append(name)
            }
        }
        return out
    }

    private static let hubProbeNames = ["memory", "gmail", "google", "simplefin", "fetch", "time"]

    nonisolated private static func probeBuiltinHubServers(base: String, token: String) async -> [String] {
        await withTaskGroup(of: (String, Bool).self) { group in
            for name in hubProbeNames {
                group.addTask {
                    let endpoint = URL(string: "\(base)/servers/\(name)/mcp")
                    guard let endpoint else { return (name, false) }
                    let ok = await hubMCPInitializeSucceeds(endpoint: endpoint, token: token)
                    return (name, ok)
                }
            }
            var found: [String] = []
            for await (name, ok) in group where ok {
                found.append(name)
            }
            return found
        }
    }

    nonisolated private static func hubMCPInitializeSucceeds(endpoint: URL, token: String) async -> Bool {
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.timeoutInterval = 8
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json, text/event-stream", forHTTPHeaderField: "Accept")
        let trimmedToken = token.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedToken.isEmpty {
            request.setValue("Bearer \(trimmedToken)", forHTTPHeaderField: "Authorization")
        }
        let body: [String: Any] = [
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": [
                "protocolVersion": "2025-06-18",
                "capabilities": [:] as [String: Any],
                "clientInfo": ["name": "Nexus", "version": "1.2"],
            ],
        ]
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse else { return false }
            return http.statusCode == 200
        } catch {
            return false
        }
    }
}

private extension String {
    var nilIfEmpty: String? {
        isEmpty ? nil : self
    }
}