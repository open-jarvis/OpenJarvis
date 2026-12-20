import Foundation

// MARK: - JSON Value

nonisolated enum JSONValue: Codable, Sendable, Hashable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case null
    case array([JSONValue])
    case object([String: JSONValue])

    var stringValue: String? {
        if case let .string(s) = self { return s }
        return nil
    }

    var doubleValue: Double? {
        if case let .number(n) = self { return n }
        if case let .string(s) = self, let n = Double(s) { return n }
        return nil
    }

    var boolValue: Bool? {
        if case let .bool(b) = self { return b }
        return nil
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let b = try? container.decode(Bool.self) {
            self = .bool(b)
        } else if let n = try? container.decode(Double.self) {
            self = .number(n)
        } else if let s = try? container.decode(String.self) {
            self = .string(s)
        } else if let a = try? container.decode([JSONValue].self) {
            self = .array(a)
        } else if let o = try? container.decode([String: JSONValue].self) {
            self = .object(o)
        } else {
            throw DecodingError.dataCorruptedError(in: container, debugDescription: "Unsupported JSON value")
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case let .string(s): try container.encode(s)
        case let .number(n): try container.encode(n)
        case let .bool(b): try container.encode(b)
        case .null: try container.encodeNil()
        case let .array(a): try container.encode(a)
        case let .object(o): try container.encode(o)
        }
    }
}

// MARK: - Chat Messages

nonisolated struct OllamaChatMessage: Codable, Sendable {
    let role: String
    let content: String
    let images: [String]?
    let toolCalls: [OllamaToolCall]?
    let toolName: String?

    enum CodingKeys: String, CodingKey {
        case role, content, images
        case toolCalls = "tool_calls"
        case toolName = "tool_name"
    }

    init(
        role: String,
        content: String,
        images: [String]? = nil,
        toolCalls: [OllamaToolCall]? = nil,
        toolName: String? = nil
    ) {
        self.role = role
        self.content = content
        self.images = images
        self.toolCalls = toolCalls
        self.toolName = toolName
    }
}

nonisolated struct OllamaToolCall: Codable, Sendable {
    struct Function: Codable, Sendable {
        let name: String
        let arguments: [String: JSONValue]

        enum CodingKeys: String, CodingKey { case name, arguments }

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            name = try container.decode(String.self, forKey: .name)
            if let dict = try? container.decode([String: JSONValue].self, forKey: .arguments) {
                arguments = dict
            } else if let jsonString = try? container.decode(String.self, forKey: .arguments),
                      let data = jsonString.data(using: .utf8),
                      let dict = try? JSONDecoder().decode([String: JSONValue].self, from: data) {
                arguments = dict
            } else {
                arguments = [:]
            }
        }

        func encode(to encoder: Encoder) throws {
            var container = encoder.container(keyedBy: CodingKeys.self)
            try container.encode(name, forKey: .name)
            try container.encode(arguments, forKey: .arguments)
        }
    }

    let function: Function
}

nonisolated struct OllamaTool: Encodable, Sendable {
    let type: String
    let function: Function

    struct Function: Encodable, Sendable {
        let name: String
        let description: String
        let parameters: JSONValue
    }

    init(name: String, description: String, parameters: JSONValue) {
        type = "function"
        function = Function(name: name, description: description, parameters: parameters)
    }
}

nonisolated enum ChatStreamEvent: Sendable {
    case content(String)
    case thinking(String)
    case toolCalls([OllamaToolCall])
}

nonisolated struct OllamaModelInfo: Codable, Sendable, Identifiable, Hashable {
    let name: String
    let size: Int64?
    var id: String { name }
}

nonisolated enum OllamaError: LocalizedError {
    case invalidURL
    case http(Int, String)
    case decoding
    case server(String)
    case unreachable(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL:
            "The server URL is invalid. Check it in Settings (e.g. http://100.x.y.z:11434)."
        case let .http(code, body):
            body.isEmpty ? "Server returned HTTP \(code)." : "Server returned HTTP \(code): \(body)"
        case .decoding:
            "Couldn't understand the server's response."
        case let .server(message):
            message
        case let .unreachable(detail):
            "Can't reach your Ollama server (\(detail)). Make sure Tailscale is connected on this device and Ollama is running."
        }
    }
}

nonisolated struct OllamaClient: Sendable {
    let baseURL: URL

    init(baseURL: URL) {
        self.baseURL = baseURL
    }

    private struct ChatRequest: Encodable {
        let model: String
        let messages: [OllamaChatMessage]
        let stream: Bool
        let tools: [OllamaTool]?
        /// nil = server default; only sent to models that report the "thinking" capability.
        let think: Bool?
        let options: Options
        struct Options: Encodable { let temperature: Double }
    }

    private struct ChatChunk: Decodable {
        struct Message: Decodable {
            let content: String?
            let thinking: String?
            let toolCalls: [OllamaToolCall]?

            enum CodingKeys: String, CodingKey {
                case content, thinking
                case toolCalls = "tool_calls"
            }
        }

        let message: Message?
        let done: Bool?
        let error: String?
    }

    private struct ErrorBody: Decodable { let error: String }

    private func chatRequest(
        model: String,
        messages: [OllamaChatMessage],
        tools: [OllamaTool]?,
        temperature: Double,
        stream: Bool,
        think: Bool? = nil
    ) throws -> URLRequest {
        var request = URLRequest(url: baseURL.appending(path: "api/chat"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = 300
        request.httpBody = try JSONEncoder().encode(
            ChatRequest(
                model: model,
                messages: messages,
                stream: stream,
                tools: tools,
                think: think,
                options: .init(temperature: temperature)
            )
        )
        return request
    }

    func streamChatEvents(
        model: String,
        messages: [OllamaChatMessage],
        tools: [OllamaTool]?,
        temperature: Double,
        think: Bool? = nil
    ) -> AsyncThrowingStream<ChatStreamEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let request = try chatRequest(
                        model: model,
                        messages: messages,
                        tools: tools,
                        temperature: temperature,
                        stream: true,
                        think: think
                    )
                    let (bytes, response) = try await URLSession.shared.bytes(for: request)
                    if let http = response as? HTTPURLResponse, http.statusCode != 200 {
                        var body = ""
                        for try await line in bytes.lines { body += line }
                        throw Self.httpError(http.statusCode, Data(body.utf8))
                    }
                    let decoder = JSONDecoder()
                    for try await line in bytes.lines {
                        try Task.checkCancellation()
                        guard !line.isEmpty, let chunk = try? decoder.decode(ChatChunk.self, from: Data(line.utf8)) else { continue }
                        if let error = chunk.error { throw OllamaError.server(error) }
                        if let msg = chunk.message {
                            if let text = msg.content, !text.isEmpty {
                                continuation.yield(.content(text))
                            }
                            if let thinking = msg.thinking, !thinking.isEmpty {
                                continuation.yield(.thinking(thinking))
                            }
                            if let calls = msg.toolCalls, !calls.isEmpty {
                                continuation.yield(.toolCalls(calls))
                            }
                        }
                        if chunk.done == true { break }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: Self.map(error))
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func streamChat(model: String, messages: [OllamaChatMessage], temperature: Double) -> AsyncThrowingStream<String, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await event in streamChatEvents(
                        model: model,
                        messages: messages,
                        tools: nil,
                        temperature: temperature
                    ) {
                        if case let .content(text) = event {
                            continuation.yield(text)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func complete(model: String, messages: [OllamaChatMessage], temperature: Double, think: Bool? = nil) async throws -> String {
        let request = try chatRequest(
            model: model,
            messages: messages,
            tools: nil,
            temperature: temperature,
            stream: false,
            think: think
        )
        let data = try await send(request)
        guard let chunk = try? JSONDecoder().decode(ChatChunk.self, from: data) else { throw OllamaError.decoding }
        if let error = chunk.error { throw OllamaError.server(error) }
        return chunk.message?.content ?? ""
    }

    func listModels() async throws -> [OllamaModelInfo] {
        struct Tags: Decodable { let models: [OllamaModelInfo] }
        var request = URLRequest(url: baseURL.appending(path: "api/tags"))
        request.timeoutInterval = 15
        let data = try await send(request)
        guard let tags = try? JSONDecoder().decode(Tags.self, from: data) else { throw OllamaError.decoding }
        return tags.models.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    func version() async throws -> String {
        struct Version: Decodable { let version: String }
        var request = URLRequest(url: baseURL.appending(path: "api/version"))
        request.timeoutInterval = 8
        let data = try await send(request)
        guard let version = try? JSONDecoder().decode(Version.self, from: data) else { throw OllamaError.decoding }
        return version.version
    }

    func capabilities(model: String) async throws -> Set<String> {
        struct ShowRequest: Encodable { let model: String }
        struct ShowResponse: Decodable { let capabilities: [String]? }

        var request = URLRequest(url: baseURL.appending(path: "api/show"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.timeoutInterval = 15
        request.httpBody = try JSONEncoder().encode(ShowRequest(model: model))
        let data = try await send(request)
        guard let response = try? JSONDecoder().decode(ShowResponse.self, from: data) else { throw OllamaError.decoding }
        return Set(response.capabilities ?? [])
    }

    private func send(_ request: URLRequest) async throws -> Data {
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            if let http = response as? HTTPURLResponse, http.statusCode != 200 {
                throw Self.httpError(http.statusCode, data)
            }
            return data
        } catch {
            throw Self.map(error)
        }
    }

    private static func httpError(_ code: Int, _ data: Data) -> OllamaError {
        if let body = try? JSONDecoder().decode(ErrorBody.self, from: data) {
            return .http(code, body.error)
        }
        return .http(code, String(decoding: data.prefix(300), as: UTF8.self))
    }

    private static func map(_ error: Error) -> Error {
        guard let urlError = error as? URLError else { return error }
        switch urlError.code {
        case .cannotConnectToHost, .timedOut, .notConnectedToInternet, .cannotFindHost,
             .networkConnectionLost, .dnsLookupFailed, .secureConnectionFailed:
            return OllamaError.unreachable(urlError.localizedDescription)
        case .cancelled:
            return CancellationError()
        default:
            return error
        }
    }
}