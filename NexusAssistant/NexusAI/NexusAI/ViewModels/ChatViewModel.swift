import Foundation
import Observation
import SwiftData

/// Log chat-performance timings to a file for debugging slow responses.
private let perfLogger = ChatPerfLogger()

@Observable
final class ChatViewModel {
    let conversation: Conversation
    var isStreaming = false
    var streamingText = ""
    var errorMessage: String?

    @ObservationIgnored private let context: ModelContext
    @ObservationIgnored private let settings: AppSettings
    @ObservationIgnored private var streamTask: Task<Void, Never>?
    @ObservationIgnored private var waitContinuation: CheckedContinuation<String?, Never>?
    /// Activity chips produced before the model runs (e.g. a memory saved straight from "remember that…").
    @ObservationIgnored private var pendingActivities: [String] = []
    @ObservationIgnored private static var capabilitiesCache: [String: Set<String>] = [:]
    @ObservationIgnored private static var toolsUnsupportedModels: Set<String> = []

    private static let maxToolRounds = 8
    private static let thinkingPattern = try? NSRegularExpression(
        // Closed blocks, plus an unterminated block while it is still streaming.
        pattern: "<think>[\\s\\S]*?(</think>|$)",
        options: []
    )

    init(conversation: Conversation, context: ModelContext, settings: AppSettings = .shared) {
        self.conversation = conversation
        self.context = context
        self.settings = settings
    }

    func send(text: String, images: [Data]) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !isStreaming, !trimmed.isEmpty || !images.isEmpty else { return }
        prepareConversation()
        append(Message(role: .user, content: trimmed, images: images))
        captureExplicitMemory(trimmed)
        startStream()
    }

    func sendAndWait(text: String, images: [Data] = []) async -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !isStreaming, !trimmed.isEmpty || !images.isEmpty else { return nil }
        prepareConversation()
        append(Message(role: .user, content: trimmed, images: images))
        captureExplicitMemory(trimmed)
        return await withCheckedContinuation { continuation in
            if let prior = waitContinuation {
                prior.resume(returning: nil)
            }
            waitContinuation = continuation
            startStream()
        }
    }

    func stop() {
        streamTask?.cancel()
    }

    func regenerate() {
        guard !isStreaming else { return }
        if let last = conversation.sortedMessages.last, last.role == .assistant {
            delete(last)
        }
        guard conversation.sortedMessages.last?.role == .user else { return }
        startStream()
    }

    func delete(_ message: Message) {
        conversation.messages.removeAll { $0.id == message.id }
        context.delete(message)
        try? context.save()
    }

    func modelSupportsVision() async -> Bool? {
        guard let baseURL = settings.baseURL else { return nil }
        let client = OllamaClient(baseURL: baseURL)
        let model = conversation.model.isEmpty ? settings.defaultModel : conversation.model
        guard let caps = await modelCapabilities(client: client, model: model) else { return nil }
        return caps.contains("vision")
    }

    // MARK: - Private

    private func prepareConversation() {
        if conversation.modelContext == nil { context.insert(conversation) }
        if conversation.model.isEmpty { conversation.model = settings.defaultModel }
    }

    private func append(_ message: Message) {
        message.createdAt = Date()
        conversation.messages.append(message)
        conversation.updatedAt = Date()
        try? context.save()
    }

    private func buildSystemPrompt() -> String {
        var prompt = settings.composedSystemPrompt()
        let memoryDescriptor = FetchDescriptor<MemoryItem>(sortBy: [SortDescriptor(\.createdAt)])
        if let memories = try? context.fetch(memoryDescriptor), !memories.isEmpty {
            prompt += "\n\nThings you remember about the user:\n"
            prompt += memories.map { "- \($0.content)" }.joined(separator: "\n")
        }
        if settings.toolsEnabled {
            prompt += """


            You can act, not just talk. Use your tools instead of guessing or saying you can't:
            - Anything current or online (prices, news, scores, hours, products, facts you're unsure of): web_search, then fetch_webpage on the best results to confirm. Cite sources with links. Never invent prices.
            - Where the user is or what's nearby: get_current_location, search_nearby, get_directions, get_weather.
            - Reminders and to-dos: add_task / list_tasks / complete_task. Calendar: list_calendar_events / create_calendar_event.
            - Durable facts about the user (preferences, people, work, places): remember. Earlier conversations: search_past_chats.
            - Math: calculate.
            - Wellbeing: log_care, get_care_status, start_focus, stop_focus, get_focus_status.
            After using tools, answer directly and briefly with the result.
            """
            if let skills = SkillTools.systemPromptSection(context: context) {
                prompt += "\n\n" + skills
            }
        }
        let due = CareService.dueItems(settings: settings, context: context)
        if let worst = due.max(by: { $0.minutesOverdue < $1.minutesOverdue }) {
            let friendly = worst.type.label.lowercased()
            let timing: String
            if let last = CareService.lastEvent(for: worst.type, context: context) {
                let mins = Int(Date().timeIntervalSince(last.at) / 60)
                timing = mins >= 60 ? "\(mins / 60)h since the user last logged \(friendly)" : "\(mins)m since the user last logged \(friendly)"
            } else {
                timing = "the user has not logged \(friendly) yet"
            }
            prompt += "\n\nWellbeing context: \(timing.capitalized); mention it kindly once if relevant."
        }
        if let session = FocusService.activeSession(context: context),
           let line = FocusService.wellbeingLine(session: session) {
            prompt += "\n\(line)"
        }
        return prompt
    }

    private func persistedHistory() -> [OllamaChatMessage] {
        let system = OllamaChatMessage(role: MessageRole.system.rawValue, content: buildSystemPrompt(), images: nil)
        let turns = conversation.sortedMessages.filter { !$0.isError }.map { message in
            OllamaChatMessage(
                role: message.role.rawValue,
                content: message.content,
                images: message.imageData.isEmpty ? nil : message.imageData.map { $0.base64EncodedString() }
            )
        }
        return [system] + turns
    }

    private func startStream() {
        guard let baseURL = settings.baseURL else {
            errorMessage = OllamaError.invalidURL.errorDescription
            finishWait(with: nil)
            return
        }
        let client = OllamaClient(baseURL: baseURL)
        let model = conversation.model
        let temperature = settings.temperature

        errorMessage = nil
        streamingText = ""
        isStreaming = true

        let history = persistedHistory()

        streamTask = Task {
            var failure: Error?
            var finalReply = ""
            var toolActivity: [String] = pendingActivities
            pendingActivities = []
            let totalTimer = Timer()

            do {
                let result = try await runToolLoop(
                    client: client,
                    model: model,
                    baseMessages: history,
                    temperature: temperature,
                    perfLogger: perfLogger
                )
                finalReply = result.reply
                toolActivity += result.activities
            } catch is CancellationError {
                finalReply = Self.stripThinking(streamingText).trimmingCharacters(in: .whitespacesAndNewlines)
            } catch {
                failure = error
                finalReply = Self.stripThinking(streamingText).trimmingCharacters(in: .whitespacesAndNewlines)
            }

            let reply = Self.stripThinking(finalReply).trimmingCharacters(in: .whitespacesAndNewlines)
            if !reply.isEmpty {
                let assistant = Message(role: .assistant, content: reply)
                assistant.toolActivity = toolActivity
                append(assistant)
            }
            if let failure {
                let description = failure.localizedDescription
                errorMessage = description
                if reply.isEmpty {
                    append(Message(role: .assistant, content: description, isError: true))
                }
            }

            streamingText = ""
            isStreaming = false
            streamTask = nil
            // Resume waiters (voice mode, Siri) before the extra title round-trip.
            finishWait(with: reply.isEmpty ? nil : reply)

            let totalMs = totalTimer.elapsedMillis
            if !reply.isEmpty {
                perfLogger.log("response", model: model, durationMs: totalMs)
            }

            if failure == nil, !reply.isEmpty, conversation.title == "New chat" {
                await generateTitle(client: client, model: model)
            }
            if failure == nil, !reply.isEmpty, settings.autoMemoryEnabled {
                await learnFromLastTurn(client: client, model: model)
            }
        }
    }

    private func finishWait(with value: String?) {
        waitContinuation?.resume(returning: value)
        waitContinuation = nil
    }

    private func runToolLoop(
        client: OllamaClient,
        model: String,
        baseMessages: [OllamaChatMessage],
        temperature: Double,
        perfLogger: ChatPerfLogger
    ) async throws -> (reply: String, activities: [String]) {
        let registry = ToolRegistry()
        var messages = baseMessages
        var allActivities: [String] = []
        var useTools = settings.toolsEnabled && !Self.toolsUnsupportedModels.contains(model)

        // Older Ollama versions don't report capabilities; then try tools and fall back on error.
        if useTools, let caps = await modelCapabilities(client: client, model: model), !caps.contains("tools") {
            useTools = false
        }

        let tools: [OllamaTool]? = useTools ? await ToolRegistry.allDefinitions(context: context) : nil
        // Thinking adds a long silent pause; only send the flag to models that support it.
        let caps = await modelCapabilities(client: client, model: model)
        let think: Bool? = caps?.contains("thinking") == true ? settings.thinkingEnabled : nil

        let turnStart = Timer()

        for round in 0..<Self.maxToolRounds {
            var content = ""
            var pendingToolCalls: [OllamaToolCall] = []
            let roundTimer = Timer()

            do {
                for try await event in client.streamChatEvents(
                    model: model,
                    messages: messages,
                    tools: tools,
                    temperature: temperature,
                    think: think
                ) {
                    switch event {
                    case let .content(delta):
                        content += delta
                        streamingText = Self.stripThinking(content)
                    case .thinking:
                        break
                    case let .toolCalls(calls):
                        pendingToolCalls.append(contentsOf: calls)
                    }
                }
            } catch let OllamaError.http(_, body) where tools != nil && round == 0 && body.localizedCaseInsensitiveContains("does not support tools") {
                Self.toolsUnsupportedModels.insert(model)
                return try await runToolLoop(
                    client: client,
                    model: model,
                    baseMessages: baseMessages,
                    temperature: temperature,
                    perfLogger: perfLogger
                )
            }

            perfLogger.log("round \(round)", model: model, durationMs: roundTimer.elapsedMillis)

            content = Self.stripThinking(content)

            if pendingToolCalls.isEmpty {
                let totalMs = turnStart.elapsedMillis
                perfLogger.log("complete", model: model, durationMs: totalMs)
                return (content, allActivities)
            }

            guard round < Self.maxToolRounds - 1 else {
                let fallback = content.isEmpty
                  ? "I couldn't get this sorted out in one go. Try the request in two simpler steps."
                  : content
                perfLogger.log("ran out of rounds", model: model, durationMs: turnStart.elapsedMillis)
                return (fallback, allActivities)
            }

            messages.append(OllamaChatMessage(
                role: "assistant",
                content: content,
                toolCalls: pendingToolCalls
            ))

            for call in pendingToolCalls {
                let toolTimer = Timer()
                let outcome = await registry.execute(call, context: context)
                perfLogger.log("tool: \(call.function.name)", model: model, durationMs: toolTimer.elapsedMillis)
                allActivities.append(outcome.activity)
                messages.append(OllamaChatMessage(
                    role: "tool",
                    content: outcome.result,
                    toolName: call.function.name
                ))
            }
        }

        return (streamingText, allActivities)
    }

    // MARK: - Memory

    private static let explicitMemoryPattern = try? NSRegularExpression(
        pattern: #"^(?:hey nexus[,]?\s+)?(?:please\s+)?(?:remember|don'?t forget|note|keep in mind)\s+(?:that\s+)?(.{6,})$"#,
        options: [.caseInsensitive]
    )

    /// "Remember that …" is saved immediately so it works even with models that skip tool calls.
    private func captureExplicitMemory(_ text: String) {
        let range = NSRange(text.startIndex..., in: text)
        guard let match = Self.explicitMemoryPattern?.firstMatch(in: text, range: range),
              let factRange = Range(match.range(at: 1), in: text) else { return }
        var fact = String(text[factRange]).trimmingCharacters(in: .whitespacesAndNewlines)
        while let last = fact.last, ".!".contains(last) { fact.removeLast() }
        // Questions like "remember what I said?" aren't facts.
        guard fact.count >= 6, !fact.hasSuffix("?"), !fact.lowercased().hasPrefix("what") else { return }
        if saveMemory(fact) {
            let preview = fact.count > 50 ? String(fact.prefix(50)) + "…" : fact
            pendingActivities.append("Remembered “\(preview)”")
        }
    }

    /// Inserts a memory unless an equivalent one exists. Returns true when something new was saved.
    @discardableResult
    private func saveMemory(_ fact: String) -> Bool {
        let normalized = fact.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        guard !normalized.isEmpty else { return false }
        let existing = (try? context.fetch(FetchDescriptor<MemoryItem>())) ?? []
        if existing.contains(where: { $0.content.lowercased().trimmingCharacters(in: .whitespacesAndNewlines) == normalized }) {
            return false
        }
        context.insert(MemoryItem(content: fact))
        try? context.save()
        return true
    }

    /// Quietly asks the model whether the user's last message revealed a durable fact worth keeping.
    private func learnFromLastTurn(client: OllamaClient, model: String) async {
        let messages = conversation.sortedMessages
        guard let lastUser = messages.last(where: { $0.role == .user }), lastUser.content.count >= 15 else { return }
        let existing = ((try? context.fetch(FetchDescriptor<MemoryItem>())) ?? []).map(\.content)
        let prompt = """
        Known facts about the user:
        \(existing.suffix(60).map { "- \($0)" }.joined(separator: "\n"))

        The user just said:
        \"\"\"\(lastUser.content.prefix(2000))\"\"\"

        Did the user state a NEW long-term personal fact about themselves (name, family, preferences, job, projects, home city, vehicles, health goals, routines)? Ignore questions, requests, temporary states and anything already known. Never include passwords, account numbers or other secrets.
        Reply with ONLY a JSON array of short third-person facts, e.g. ["Prefers dark roast coffee"], or [] if none.
        """
        let caps = await modelCapabilities(client: client, model: model)
        let think: Bool? = caps?.contains("thinking") == true ? false : nil
        guard let raw = try? await client.complete(
            model: model,
            messages: [OllamaChatMessage(role: "user", content: prompt)],
            temperature: 0,
            think: think
        ) else { return }
        let cleaned = Self.stripThinking(raw)
        guard let start = cleaned.firstIndex(of: "["), let end = cleaned.lastIndex(of: "]"), start < end,
              let data = String(cleaned[start...end]).data(using: .utf8),
              let facts = try? JSONDecoder().decode([String].self, from: data) else { return }
        for fact in facts.prefix(3) {
            let trimmed = fact.trimmingCharacters(in: .whitespacesAndNewlines)
            if (8...300).contains(trimmed.count) { saveMemory(trimmed) }
        }
    }

    private func modelCapabilities(client: OllamaClient, model: String) async -> Set<String>? {
        if let cached = Self.capabilitiesCache[model] { return cached }
        guard let caps = try? await client.capabilities(model: model), !caps.isEmpty else { return nil }
        Self.capabilitiesCache[model] = caps
        return caps
    }

    private static func stripThinking(_ text: String) -> String {
        guard let regex = thinkingPattern else { return text }
        let range = NSRange(text.startIndex..., in: text)
        return regex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: "")
    }

    private func generateTitle(client: OllamaClient, model: String) async {
        let transcript = conversation.sortedMessages.prefix(2).map { "\($0.role.rawValue): \($0.content.prefix(800))" }.joined(separator: "\n")
        let prompt = [
            OllamaChatMessage(role: "user", content: "\(transcript)\n\nWrite a 3-6 word title for this conversation. Reply with only the title.", images: nil),
        ]
        guard let raw = try? await client.complete(model: model, messages: prompt, temperature: 0.3) else { return }
        let title = raw
            .components(separatedBy: .newlines).first(where: { !$0.trimmingCharacters(in: .whitespaces).isEmpty })?
            .trimmingCharacters(in: CharacterSet(charactersIn: "\"'“”*#.").union(.whitespaces)) ?? ""
        guard !title.isEmpty else { return }
        conversation.title = String(title.prefix(60))
        try? context.save()
    }
}

/// Write each response turn to a perf log file so slow requests can be analyzed and tuned.
private final class ChatPerfLogger {
    private let file: URL

    init() {
        let path = NSSearchPathForDirectoriesInDomains(.cachesDirectory, .userDomainMask, true).first! + "/nexus_perf.log"
        self.file = URL(fileURLWithPath: path)
    }

    func log(_ event: String, model: String, durationMs: Int) {
        let ts = ISO8601DateFormatter().string(from: Date())
        let line = "\(ts) \(event) model=\(model) duration_ms=\(durationMs)\n"
        append(line)
    }

    private func append(_ line: String) {
        if let h = try? FileHandle(forWritingAtPath: file.path) {
            h.seekToEndFile()
            h.write(line.data(using: .utf8)!)
            h.closeFile()
        } else {
            try? line.write(to: file, atomically: false)
        }
    }
}