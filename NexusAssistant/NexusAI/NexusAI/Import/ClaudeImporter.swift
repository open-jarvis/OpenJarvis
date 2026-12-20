import Foundation
import SwiftData

// MARK: - Export types

nonisolated struct ImportedMessage: Sendable {
    let role: String
    let text: String
    let createdAt: Date
}

nonisolated struct ImportedConversation: Sendable {
    let uuid: String
    let title: String
    let createdAt: Date
    let updatedAt: Date
    let messages: [ImportedMessage]
}

nonisolated struct ImportedProject: Sendable {
    let name: String
    let instructions: String
    let docs: [(name: String, content: String)]
}

nonisolated struct ClaudeExport: Sendable {
    let conversations: [ImportedConversation]
    let memories: [String]
    let projects: [ImportedProject]
}

nonisolated struct ImportSummary: Sendable {
    public var conversationsImported: Int
    public var messagesImported: Int
    public var memoriesImported: Int
    public var skillsImported: Int
    public var conversationsSkipped: Int

    public init(
        conversationsImported: Int = 0,
        messagesImported: Int = 0,
        memoriesImported: Int = 0,
        skillsImported: Int = 0,
        conversationsSkipped: Int = 0
    ) {
        self.conversationsImported = conversationsImported
        self.messagesImported = messagesImported
        self.memoriesImported = memoriesImported
        self.skillsImported = skillsImported
        self.conversationsSkipped = conversationsSkipped
    }
}

nonisolated enum ClaudeImporterError: LocalizedError {
    case unsupportedFile
    case missingConversations
    case parseFailed(String)

    var errorDescription: String? {
        switch self {
        case .unsupportedFile: "This file doesn't look like a Claude export."
        case .missingConversations: "No conversations.json found in the export."
        case let .parseFailed(detail): "Couldn't parse the export: \(detail)"
        }
    }
}

// MARK: - ClaudeImporter

nonisolated struct ClaudeImporter: Sendable {
    private static let importedIDsKey = "claudeImportedConversationIDs"
    private static let importedModelTag = "claude (imported)"

    @MainActor
    static func save(
        _ export: ClaudeExport,
        into context: ModelContext,
        importMemories: Bool,
        importProjectsAsSkills: Bool,
        progress: (Double) -> Void
    ) async -> ImportSummary {
        var summary = ImportSummary()
        var importedIDs = loadImportedConversationIDs()

        let existingMemoryTexts: Set<String> = {
            let descriptor = FetchDescriptor<MemoryItem>()
            let items = (try? context.fetch(descriptor)) ?? []
            return Set(items.map { $0.content.lowercased() })
        }()

        let existingSkillNames: Set<String> = {
            let descriptor = FetchDescriptor<Skill>()
            let items = (try? context.fetch(descriptor)) ?? []
            return Set(items.map { $0.name.lowercased() })
        }()

        let total = Double(max(export.conversations.count, 1))
        var index = 0

        for conv in export.conversations {
            index += 1
            progress(Double(index) / total * 0.85)

            if importedIDs.contains(conv.uuid) {
                summary.conversationsSkipped += 1
                continue
            }

            let conversation = Conversation(title: conv.title, model: importedModelTag)
            conversation.createdAt = conv.createdAt
            conversation.updatedAt = conv.updatedAt

            for msg in conv.messages {
                let role: MessageRole = msg.role == "user" ? .user : .assistant
                let message = Message(role: role, content: msg.text)
                message.createdAt = msg.createdAt
                message.conversation = conversation
                conversation.messages.append(message)
                summary.messagesImported += 1
            }

            context.insert(conversation)
            importedIDs.insert(conv.uuid)
            summary.conversationsImported += 1

            if summary.conversationsImported % 25 == 0 {
                try? context.save()
                persistImportedConversationIDs(importedIDs)
                await Task.yield()
            }
        }

        if importMemories {
            for fact in export.memories {
                let key = fact.lowercased()
                guard !existingMemoryTexts.contains(key) else { continue }
                context.insert(MemoryItem(content: fact))
                summary.memoriesImported += 1
            }
        }

        if importProjectsAsSkills {
            for project in export.projects {
                let slug = skillSlug(from: project.name)
                guard !slug.isEmpty, !existingSkillNames.contains(slug.lowercased()) else { continue }

                var body = project.instructions
                if !project.docs.isEmpty {
                    body += "\n\n## Project files\n"
                    for doc in project.docs {
                        body += "\n### \(doc.name)\n\(doc.content)\n"
                    }
                }
                if body.count > 20_000 {
                    body = String(body.prefix(20_000)) + "\n…"
                }

                let summaryLine = "Context and instructions from the Claude project “\(project.name)”"
                let skill = Skill(name: slug, summary: summaryLine, instructions: body)
                context.insert(skill)
                summary.skillsImported += 1
            }
        }

        try? context.save()
        persistImportedConversationIDs(importedIDs)
        progress(1.0)
        return summary
    }

    @MainActor
    static func extractMemories(
        from context: ModelContext,
        client: OllamaClient,
        model: String,
        maxConversations: Int = 40,
        progress: (Double) -> Void
    ) async -> [String] {
        var descriptor = FetchDescriptor<Conversation>(
            predicate: #Predicate { $0.model == "claude (imported)" },
            sortBy: [SortDescriptor(\.updatedAt, order: .reverse)]
        )
        descriptor.fetchLimit = maxConversations

        let conversations = (try? context.fetch(descriptor)) ?? []
        guard !conversations.isEmpty else {
            progress(1.0)
            return []
        }

        var userTexts: [String] = []
        for conv in conversations {
            for msg in conv.sortedMessages where msg.role == .user {
                let t = msg.content.trimmingCharacters(in: .whitespacesAndNewlines)
                if !t.isEmpty { userTexts.append(t) }
            }
        }

        guard !userTexts.isEmpty else {
            progress(1.0)
            return []
        }

        let batches = batchStrings(userTexts, maxChars: 6000)
        var candidates: [String] = []
        let batchCount = Double(max(batches.count, 1))

        for (i, batch) in batches.enumerated() {
            progress(Double(i) / batchCount * 0.95)

            let prompt = """
            Review these excerpts from the user's past chat messages. Return ONLY a JSON array of short third-person durable facts about the user (preferences, work, projects, people, places, tools they use). Each fact one string, 8–200 characters. No markdown, no commentary. Do not include secrets, passwords, financial account numbers, or one-off trivia. Example: ["Works as a software engineer","Prefers dark mode UIs"]

            Messages:
            \(batch)
            """

            let messages = [OllamaChatMessage(role: "user", content: prompt)]
            guard let raw = try? await client.complete(model: model, messages: messages, temperature: 0.2) else {
                continue
            }
            candidates.append(contentsOf: parseJSONStringArray(from: raw))
            await Task.yield()
        }

        progress(1.0)
        return dedupeFacts(candidates)
    }

    static func parse(fileData: Data, fileName: String) throws -> ClaudeExport {
        let lower = fileName.lowercased()
        if lower.hasSuffix(".zip") {
            return try parseZip(fileData)
        }
        if lower.hasSuffix(".json") {
            return try parseBareJSON(fileData, fileName: URL(fileURLWithPath: fileName).lastPathComponent)
        }
        if fileData.starts(with: [0x50, 0x4b]) {
            return try parseZip(fileData)
        }
        if let obj = try? JSONSerialization.jsonObject(with: fileData) {
            if let _ = obj as? [Any] {
                let convs = try parseConversationsJSON(fileData)
                return ClaudeExport(conversations: convs, memories: [], projects: [])
            }
        }
        throw ClaudeImporterError.unsupportedFile
    }

    // MARK: - ZIP / JSON loading

    private static func parseZip(_ data: Data) throws -> ClaudeExport {
        let zip = try ZipReader(data: data)
        let names = zip.entryNames()

        func dataForLastComponent(_ component: String) throws -> Data? {
            guard let path = names.first(where: { URL(fileURLWithPath: $0).lastPathComponent == component }) else {
                return nil
            }
            return try zip.extract(path)
        }

        guard let convData = try dataForLastComponent("conversations.json") else {
            throw ClaudeImporterError.missingConversations
        }

        let conversations = try parseConversationsJSON(convData)
        let memories: [String]
        if let memData = try dataForLastComponent("memories.json") {
            memories = parseMemoriesJSON(memData)
        } else {
            memories = []
        }

        let projects: [ImportedProject]
        if let projData = try dataForLastComponent("projects.json") {
            projects = try parseProjectsJSON(projData)
        } else {
            projects = []
        }

        return ClaudeExport(conversations: conversations, memories: memories, projects: projects)
    }

    private static func parseBareJSON(_ data: Data, fileName: String) throws -> ClaudeExport {
        switch fileName.lowercased() {
        case "conversations.json":
            return ClaudeExport(conversations: try parseConversationsJSON(data), memories: [], projects: [])
        case "memories.json":
            return ClaudeExport(conversations: [], memories: parseMemoriesJSON(data), projects: [])
        case "projects.json":
            return ClaudeExport(conversations: [], memories: [], projects: try parseProjectsJSON(data))
        default:
            if (try? JSONSerialization.jsonObject(with: data) as? [Any]) != nil {
                return ClaudeExport(conversations: try parseConversationsJSON(data), memories: [], projects: [])
            }
            throw ClaudeImporterError.unsupportedFile
        }
    }

    // MARK: - conversations.json

    private static func parseConversationsJSON(_ data: Data) throws -> [ImportedConversation] {
        guard let array = try JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
            throw ClaudeImporterError.parseFailed("conversations.json must be a JSON array")
        }

        var result: [ImportedConversation] = []
        result.reserveCapacity(array.count)

        for obj in array {
            guard let uuid = obj["uuid"] as? String, !uuid.isEmpty else { continue }

            var title = (obj["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let createdAt = parseClaudeDate(obj["created_at"]) ?? Date(timeIntervalSince1970: 0)
            let updatedAt = parseClaudeDate(obj["updated_at"]) ?? createdAt

            let rawMessages = (obj["chat_messages"] as? [[String: Any]]) ?? []
            var messages: [ImportedMessage] = []

            for raw in rawMessages {
                let sender = (raw["sender"] as? String ?? "").lowercased()
                let role: String
                switch sender {
                case "human", "user": role = "user"
                case "assistant": role = "assistant"
                default: continue
                }

                var text = (raw["text"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                if text.isEmpty {
                    text = extractTextFromContentBlocks(raw["content"])
                }

                if let attachments = raw["attachments"] as? [[String: Any]] {
                    for att in attachments {
                        let fileName = att["file_name"] as? String ?? "attachment"
                        let extracted = att["extracted_content"] as? String ?? ""
                        guard !extracted.isEmpty else { continue }
                        let snippet = String(extracted.prefix(4000))
                        let block = "[Attachment: \(fileName)]\n\(snippet)"
                        text = text.isEmpty ? block : text + "\n\n" + block
                    }
                }

                text = text.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { continue }

                let msgDate = parseClaudeDate(raw["created_at"]) ?? createdAt
                messages.append(ImportedMessage(role: role, text: text, createdAt: msgDate))
            }

            guard !messages.isEmpty else { continue }

            if title.isEmpty {
                title = fallbackTitle(from: messages)
            }

            result.append(
                ImportedConversation(
                    uuid: uuid,
                    title: title,
                    createdAt: createdAt,
                    updatedAt: updatedAt,
                    messages: messages
                )
            )
        }

        return result
    }

    private static func extractTextFromContentBlocks(_ value: Any?) -> String {
        guard let blocks = value as? [[String: Any]] else { return "" }
        var parts: [String] = []
        for block in blocks {
            let type = (block["type"] as? String ?? "").lowercased()
            switch type {
            case "text":
                if let t = block["text"] as? String, !t.isEmpty {
                    parts.append(t)
                }
            case "tool_use", "tool_result", "thinking":
                continue
            default:
                if let t = block["text"] as? String, !t.isEmpty {
                    parts.append(t)
                }
            }
        }
        return parts.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func fallbackTitle(from messages: [ImportedMessage]) -> String {
        guard let first = messages.first(where: { $0.role == "user" }) else {
            return "Imported chat"
        }
        let trimmed = first.text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.count <= 60 { return trimmed.isEmpty ? "Imported chat" : trimmed }
        return String(trimmed.prefix(60)) + "…"
    }

    // MARK: - memories.json

    private static func parseMemoriesJSON(_ data: Data) -> [String] {
        guard let root = try? JSONSerialization.jsonObject(with: data) else { return [] }
        var collected: [String] = []
        collectMemoryStrings(from: root, into: &collected)
        return splitAndFilterMemoryFacts(collected)
    }

    private static func collectMemoryStrings(from value: Any, into output: inout [String]) {
        if let dict = value as? [String: Any] {
            for (key, child) in dict {
                let lower = key.lowercased()
                if lower.contains("memory") || lower.contains("memories") {
                    harvestStrings(child, into: &output)
                }
                collectMemoryStrings(from: child, into: &output)
            }
        } else if let array = value as? [Any] {
            for item in array {
                collectMemoryStrings(from: item, into: &output)
            }
        }
    }

    private static func harvestStrings(_ value: Any, into output: inout [String]) {
        if let s = value as? String {
            output.append(s)
        } else if let array = value as? [Any] {
            for item in array {
                harvestStrings(item, into: &output)
            }
        } else if let dict = value as? [String: Any] {
            for child in dict.values {
                harvestStrings(child, into: &output)
            }
        }
    }

    private static func splitAndFilterMemoryFacts(_ blobs: [String]) -> [String] {
        var facts: [String] = []
        for blob in blobs {
            let lines = blob.components(separatedBy: .newlines)
            for line in lines {
                var t = line.trimmingCharacters(in: .whitespacesAndNewlines)
                if t.isEmpty { continue }
                t = stripListPrefix(t)
                let count = t.count
                guard count >= 8, count <= 400 else { continue }
                facts.append(t)
            }
        }
        return dedupeFacts(facts)
    }

    private static func stripListPrefix(_ line: String) -> String {
        var t = line
        if t.hasPrefix("- ") || t.hasPrefix("* ") {
            t = String(t.dropFirst(2))
        }
        if let dot = t.firstIndex(of: "."), t.distance(from: t.startIndex, to: dot) <= 3 {
            let prefix = t[..<dot]
            if prefix.allSatisfy(\.isNumber) {
                t = String(t[t.index(after: dot)...])
            }
        }
        return t.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // MARK: - projects.json

    private static func parseProjectsJSON(_ data: Data) throws -> [ImportedProject] {
        guard let array = try JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
            throw ClaudeImporterError.parseFailed("projects.json must be a JSON array")
        }

        return array.compactMap { obj in
            let name = (obj["name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty else { return nil }
            let instructions = (obj["prompt_template"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            var docs: [(String, String)] = []
            if let docList = obj["docs"] as? [[String: Any]] {
                for doc in docList {
                    let fileName = doc["filename"] as? String ?? doc["file_name"] as? String ?? "doc"
                    let content = doc["content"] as? String ?? ""
                    if !content.isEmpty {
                        docs.append((fileName, content))
                    }
                }
            }
            return ImportedProject(name: name, instructions: instructions, docs: docs)
        }
    }

    // MARK: - Dates

    private static let isoFormatters: [ISO8601DateFormatter] = {
        let withFrac = ISO8601DateFormatter()
        withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return [withFrac, plain]
    }()

    private static let posixFormatters: [DateFormatter] = {
        let f1 = DateFormatter()
        f1.locale = Locale(identifier: "en_US_POSIX")
        f1.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'"
        f1.timeZone = TimeZone(secondsFromGMT: 0)
        let f2 = DateFormatter()
        f2.locale = Locale(identifier: "en_US_POSIX")
        f2.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
        f2.timeZone = TimeZone(secondsFromGMT: 0)
        let f3 = DateFormatter()
        f3.locale = Locale(identifier: "en_US_POSIX")
        f3.dateFormat = "yyyy-MM-dd'T'HH:mm:ss'Z'"
        f3.timeZone = TimeZone(secondsFromGMT: 0)
        let f4 = DateFormatter()
        f4.locale = Locale(identifier: "en_US_POSIX")
        f4.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSSSSSXXXXX"
        f4.timeZone = TimeZone(secondsFromGMT: 0)
        return [f1, f2, f3, f4]
    }()

    private static func parseClaudeDate(_ value: Any?) -> Date? {
        guard let value else { return nil }
        if let s = value as? String {
            let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
            for f in isoFormatters {
                if let d = f.date(from: trimmed) { return d }
            }
            for f in posixFormatters {
                if let d = f.date(from: trimmed) { return d }
            }
            if trimmed.contains("+00:00") {
                let normalized = trimmed.replacingOccurrences(of: "+00:00", with: "Z")
                for f in isoFormatters {
                    if let d = f.date(from: normalized) { return d }
                }
                for f in posixFormatters {
                    if let d = f.date(from: normalized) { return d }
                }
            }
        }
        if let n = value as? Double {
            return Date(timeIntervalSince1970: n > 1_000_000_000_000 ? n / 1000 : n)
        }
        return nil
    }

    // MARK: - LLM helpers

    private static func batchStrings(_ strings: [String], maxChars: Int) -> [String] {
        var batches: [String] = []
        var current = ""
        for s in strings {
            let piece = s.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !piece.isEmpty else { continue }
            let addition = current.isEmpty ? piece : current + "\n---\n" + piece
            if addition.count > maxChars, !current.isEmpty {
                batches.append(current)
                current = piece
            } else if addition.count > maxChars {
                var start = piece.startIndex
                while start < piece.endIndex {
                    let end = piece.index(start, offsetBy: maxChars, limitedBy: piece.endIndex) ?? piece.endIndex
                    batches.append(String(piece[start ..< end]))
                    start = end
                }
                current = ""
            } else {
                current = addition
            }
        }
        if !current.isEmpty { batches.append(current) }
        return batches
    }

    private static func parseJSONStringArray(from text: String) -> [String] {
        guard let start = text.firstIndex(of: "["),
              let end = text.lastIndex(of: "]"),
              start < end else { return [] }
        let slice = text[start ... end]
        guard let data = String(slice).data(using: .utf8),
              let array = try? JSONSerialization.jsonObject(with: data) as? [Any] else { return [] }
        return array.compactMap { item in
            guard let s = item as? String else { return nil }
            let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
            return t.isEmpty ? nil : t
        }
    }

    // MARK: - Persistence helpers

    private static func loadImportedConversationIDs() -> Set<String> {
        let list = UserDefaults.standard.stringArray(forKey: importedIDsKey) ?? []
        return Set(list)
    }

    private static func persistImportedConversationIDs(_ ids: Set<String>) {
        UserDefaults.standard.set(Array(ids), forKey: importedIDsKey)
    }

    private static func skillSlug(from name: String) -> String {
        let lower = name.lowercased()
        let mapped = lower.unicodeScalars.map { scalar -> Character in
            if CharacterSet.alphanumerics.contains(scalar) { return Character(scalar) }
            if scalar == " " || scalar == "-" || scalar == "_" { return "-" }
            return "-"
        }
        var slug = String(mapped)
        while slug.contains("--") { slug = slug.replacingOccurrences(of: "--", with: "-") }
        slug = slug.trimmingCharacters(in: CharacterSet(charactersIn: "-"))
        if slug.count > 48 { slug = String(slug.prefix(48)) }
        return slug
    }

    private static func dedupeFacts(_ facts: [String]) -> [String] {
        var seen = Set<String>()
        var result: [String] = []
        for fact in facts {
            let key = fact.lowercased()
            guard !seen.contains(key) else { continue }
            seen.insert(key)
            result.append(fact)
        }
        return result
    }
}