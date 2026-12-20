import Foundation

nonisolated struct MCPToolInfo: Sendable, Hashable {
    let name: String
    let description: String
    let inputSchema: JSONValue
}

nonisolated enum MCPError: LocalizedError, Sendable {
    case invalidURL
    case http(Int, String)
    case unauthorized
    case jsonRPC(code: Int, message: String)
    case decoding(String)
    case timeout
    case unreachable(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL:
            "The MCP server URL is invalid."
        case let .http(code, body):
            body.isEmpty ? "MCP server returned HTTP \(code)." : "MCP server HTTP \(code): \(body)"
        case .unauthorized:
            "Unauthorized — check the token for this MCP server."
        case let .jsonRPC(_, message):
            message
        case let .decoding(detail):
            "Couldn't parse MCP response: \(detail)"
        case .timeout:
            "The MCP server took too long to respond."
        case let .unreachable(detail):
            "Can't reach the MCP server (\(detail))."
        }
    }
}

/// JSON-RPC 2.0 client for one MCP server (Streamable HTTP transport).
actor MCPClient {
    private let endpoint: URL
    private let authToken: String?
    private let session: URLSession

    private var sessionID: String?
    private var protocolVersion = "2025-06-18"
    private var initialized = false
    private var requestID: Int = 0

    init(endpoint: URL, authToken: String?) {
        self.endpoint = endpoint
        self.authToken = authToken?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 120
        session = URLSession(configuration: config)
    }

    func initialize() async throws {
        let id = nextID()
        let params: JSONValue = .object([
            "protocolVersion": .string(protocolVersion),
            "capabilities": .object([:]),
            "clientInfo": .object([
                "name": .string("Nexus"),
                "version": .string("1.2"),
            ]),
        ])
        let (data, headers) = try await post(
            method: "initialize",
            params: params,
            id: id,
            timeout: 10
        )
        if let sid = headerValue("mcp-session-id", in: headers) {
            sessionID = sid
        }
        if let negotiated = headerValue("mcp-protocol-version", in: headers) {
            protocolVersion = negotiated
        }
        if let result = try? Self.extractResult(data: data, matchingID: id),
           case let .object(body) = result,
           let negotiated = body["protocolVersion"]?.stringValue, !negotiated.isEmpty {
            protocolVersion = negotiated
        }
        do {
            try await sendInitializedNotification()
            initialized = true
        } catch {
            sessionID = nil
            initialized = false
            throw error
        }
    }

    func listTools() async throws -> [MCPToolInfo] {
        try await ensureInitialized()
        var all: [MCPToolInfo] = []
        var cursor: String?
        var pageCount = 0
        let maxPages = 20
        repeat {
            try Task.checkCancellation()
            var paramsObject: [String: JSONValue] = [:]
            if let cursor { paramsObject["cursor"] = .string(cursor) }
            let params: JSONValue = paramsObject.isEmpty ? .object([:]) : .object(paramsObject)
            let previousCursor = cursor
            let result = try await rpc(method: "tools/list", params: params, timeout: 10)
            let (tools, next) = Self.parseToolList(result)
            if tools.isEmpty {
                break
            }
            all.append(contentsOf: tools)
            pageCount += 1
            if pageCount >= maxPages {
                break
            }
            if let next {
                if let previousCursor, next == previousCursor {
                    break
                }
                cursor = next
            } else {
                cursor = nil
            }
        } while cursor != nil
        return all
    }

    func callTool(name: String, arguments: [String: JSONValue]) async throws -> String {
        try await ensureInitialized()
        let params: JSONValue = .object([
            "name": .string(name),
            "arguments": .object(arguments),
        ])
        let result = try await rpc(method: "tools/call", params: params, timeout: 45)
        return Self.formatCallToolResult(result)
    }

  // MARK: - Private

    private func ensureInitialized() async throws {
        if !initialized {
            try await initialize()
        }
    }

    private func sendInitializedNotification() async throws {
        let (_, response) = try await rawPost(
            body: encodeNotification(method: "notifications/initialized", params: nil),
            timeout: 10
        )
        if let http = response as? HTTPURLResponse {
            guard (200...299).contains(http.statusCode) || http.statusCode == 202 else {
                throw mapHTTP(http.statusCode, body: "")
            }
        }
    }

    private func rpc(
        method: String,
        params: JSONValue,
        timeout: TimeInterval,
        allowSessionRetry: Bool = true
    ) async throws -> JSONValue {
        do {
            return try await performRPC(method: method, params: params, timeout: timeout)
        } catch let error as MCPError {
            if case .http(404, _) = error, sessionID != nil, allowSessionRetry {
                sessionID = nil
                initialized = false
                try await initialize()
                return try await rpc(
                    method: method,
                    params: params,
                    timeout: timeout,
                    allowSessionRetry: false
                )
            }
            throw error
        }
    }

    private func performRPC(method: String, params: JSONValue, timeout: TimeInterval) async throws -> JSONValue {
        let id = nextID()
        let (data, _) = try await post(method: method, params: params, id: id, timeout: timeout)
        return try Self.extractResult(data: data, matchingID: id)
    }

    private func post(
        method: String,
        params: JSONValue?,
        id: Int?,
        timeout: TimeInterval
    ) async throws -> (Data, [AnyHashable: Any]) {
        let body: Data
        if let id {
            body = encodeRequest(id: id, method: method, params: params)
        } else {
            body = encodeNotification(method: method, params: params)
        }
        let isRequest = id != nil
        let (data, response) = try await rawPost(body: body, timeout: timeout)
        var headers: [AnyHashable: Any] = [:]
        if let http = response as? HTTPURLResponse {
            headers = http.allHeaderFields
            if let sid = headerValue("mcp-session-id", in: http.allHeaderFields) {
                sessionID = sid
            }
            if http.statusCode == 401 { throw MCPError.unauthorized }
            if isRequest {
                guard (200 ... 299).contains(http.statusCode) else {
                    let bodyText = String(decoding: data.prefix(400), as: UTF8.self)
                    throw mapHTTP(http.statusCode, body: bodyText)
                }
                if data.isEmpty {
                    throw MCPError.decoding("Empty response body for JSON-RPC request.")
                }
            } else {
                guard (200 ... 299).contains(http.statusCode) || http.statusCode == 202 else {
                    let bodyText = String(decoding: data.prefix(400), as: UTF8.self)
                    throw mapHTTP(http.statusCode, body: bodyText)
                }
            }
        }
        return (data, headers)
    }

    private func rawPost(body: Data, timeout: TimeInterval) async throws -> (Data, URLResponse) {
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.httpBody = body
        request.timeoutInterval = timeout
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json, text/event-stream", forHTTPHeaderField: "Accept")
        if let authToken {
            request.setValue("Bearer \(authToken)", forHTTPHeaderField: "Authorization")
        }
        if let sessionID {
            request.setValue(sessionID, forHTTPHeaderField: "Mcp-Session-Id")
        }
        if initialized || sessionID != nil {
            request.setValue(protocolVersion, forHTTPHeaderField: "MCP-Protocol-Version")
        }

        let capturedSession = session
        return try await withThrowingTaskGroup(of: (Data, URLResponse).self) { group in
            group.addTask {
                do {
                    return try await capturedSession.data(for: request)
                } catch {
                    throw Self.mapTransport(error)
                }
            }
            group.addTask {
                try await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
                throw MCPError.timeout
            }
            defer { group.cancelAll() }
            guard let result = try await group.next() else {
                throw MCPError.timeout
            }
            if let http = result.1 as? HTTPURLResponse,
               let sid = headerValue("mcp-session-id", in: http.allHeaderFields) {
                sessionID = sid
            }
            return result
        }
    }

    private func nextID() -> Int {
        requestID += 1
        return requestID
    }

    private func mapHTTP(_ code: Int, body: String) -> MCPError {
        if code == 401 { return .unauthorized }
        return .http(code, body)
    }

    private func headerValue(_ name: String, in headers: [AnyHashable: Any]) -> String? {
        for (key, value) in headers {
            guard let keyStr = key as? String, keyStr.lowercased() == name.lowercased() else { continue }
            if let s = value as? String { return s.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty }
        }
        return nil
    }

    private func encodeRequest(id: Int, method: String, params: JSONValue?) -> Data {
        var object: [String: JSONValue] = [
            "jsonrpc": .string("2.0"),
            "id": .number(Double(id)),
            "method": .string(method),
        ]
        if let params { object["params"] = params }
        return (try? JSONEncoder().encode(object)) ?? Data()
    }

    private func encodeNotification(method: String, params: JSONValue?) -> Data {
        var object: [String: JSONValue] = [
            "jsonrpc": .string("2.0"),
            "method": .string(method),
        ]
        if let params { object["params"] = params }
        return (try? JSONEncoder().encode(object)) ?? Data()
    }

    private static func extractResult(data: Data, matchingID id: Int) throws -> JSONValue {
        let payloads = parseResponsePayloads(data: data)
        for payload in payloads {
            guard let message = try? JSONDecoder().decode(JSONRPCMessage.self, from: payload) else { continue }
            guard let messageID = message.id, messageID.matches(id) else { continue }
            if let error = message.error {
                throw MCPError.jsonRPC(code: error.code, message: error.message)
            }
            if let result = message.result { return result }
        }
        if let single = try? JSONDecoder().decode(JSONRPCMessage.self, from: data),
           let messageID = single.id, messageID.matches(id) {
            if let error = single.error {
                throw MCPError.jsonRPC(code: error.code, message: error.message)
            }
            if let result = single.result { return result }
        }
        throw MCPError.decoding("No JSON-RPC result for id \(id).")
    }

    private static func parseResponsePayloads(data: Data) -> [Data] {
        guard let text = String(data: data, encoding: .utf8) else { return [data] }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("{") || trimmed.hasPrefix("[") {
            return [data]
        }
        var payloads: [Data] = []
        var currentDataLines: [String] = []

        func flush() {
            guard !currentDataLines.isEmpty else { return }
            let joined = currentDataLines.joined(separator: "\n")
            if let d = joined.data(using: .utf8) { payloads.append(d) }
            currentDataLines = []
        }

        for line in text.components(separatedBy: .newlines) {
            if line.isEmpty {
                flush()
                continue
            }
            if line.hasPrefix(":") { continue }
            if line.hasPrefix("data:") {
                var value = String(line.dropFirst("data:".count))
                if value.first == " " { value.removeFirst() }
                currentDataLines.append(value)
            } else if line.hasPrefix("event:") || line.hasPrefix("id:") {
                continue
            } else {
                flush()
            }
        }
        flush()
        return payloads.isEmpty ? [data] : payloads
    }

    private static func parseToolList(_ result: JSONValue) -> ([MCPToolInfo], String?) {
        guard case let .object(root) = result else { return ([], nil) }
        let nextCursor = root["nextCursor"]?.stringValue
        guard case let .array(items)? = root["tools"] else { return ([], nextCursor) }
        let tools: [MCPToolInfo] = items.compactMap { item in
            guard case let .object(obj) = item,
                  let name = obj["name"]?.stringValue else { return nil }
            let description = obj["description"]?.stringValue ?? ""
            let schema = obj["inputSchema"] ?? .object(["type": .string("object"), "properties": .object([:])])
            return MCPToolInfo(name: name, description: description, inputSchema: schema)
        }
        return (tools, nextCursor)
    }

    private static func formatCallToolResult(_ result: JSONValue) -> String {
        guard case let .object(root) = result else {
            return encodeJSONValue(result)
        }
        var parts: [String] = []
        let isError = root["isError"]?.boolValue ?? false

        if case let .array(content)? = root["content"] {
            for item in content {
                parts.append(contentPiece(item))
            }
        }

        var text = parts.joined(separator: "\n")
        if text.isEmpty, let structured = root["structuredContent"] {
            text = encodeJSONValue(structured)
        }

        if isError {
            text = "Tool error: " + (text.isEmpty ? "Unknown error" : text)
        }
        return text
    }

    private static func contentPiece(_ value: JSONValue) -> String {
        guard case let .object(obj) = value else { return encodeJSONValue(value) }
        let type = obj["type"]?.stringValue ?? ""
        switch type {
        case "text":
            return obj["text"]?.stringValue ?? ""
        case "image", "audio":
            return "[image]"
        case "resource":
            if let text = obj["text"]?.stringValue, !text.isEmpty { return text }
            if let resource = obj["resource"], case let .object(res) = resource {
                if let text = res["text"]?.stringValue, !text.isEmpty { return text }
                if let uri = res["uri"]?.stringValue { return uri }
            }
            if let uri = obj["uri"]?.stringValue { return uri }
            return encodeJSONValue(value)
        default:
            if let text = obj["text"]?.stringValue { return text }
            return encodeJSONValue(value)
        }
    }

    private static func encodeJSONValue(_ value: JSONValue) -> String {
        guard let data = try? JSONEncoder().encode(value),
              let s = String(data: data, encoding: .utf8) else { return "" }
        return s
    }

    private static func mapTransport(_ error: Error) -> MCPError {
        if let url = error as? URLError {
            switch url.code {
            case .timedOut:
                return .timeout
            case .cancelled:
                return .timeout
            case .cannotConnectToHost, .notConnectedToInternet, .cannotFindHost,
                 .networkConnectionLost, .dnsLookupFailed, .secureConnectionFailed:
                return .unreachable(url.localizedDescription)
            default:
                return .unreachable(url.localizedDescription)
            }
        }
        if let mcp = error as? MCPError { return mcp }
        return .unreachable(error.localizedDescription)
    }
}

// MARK: - JSON-RPC helpers

nonisolated private struct JSONRPCMessage: Decodable {
    struct ErrorBody: Decodable {
        let code: Int
        let message: String
    }

    let id: JSONRPCID?
    let result: JSONValue?
    let error: ErrorBody?
}

nonisolated private enum JSONRPCID: Decodable {
    case int(Int)
    case string(String)

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let i = try? container.decode(Int.self) {
            self = .int(i)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSON-RPC id")
        }
    }

    func matches(_ id: Int) -> Bool {
        switch self {
        case let .int(i): return i == id
        case let .string(s): return s == "\(id)"
        }
    }
}

nonisolated private extension String {
    var nilIfEmpty: String? {
        isEmpty ? nil : self
    }
}