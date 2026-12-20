import Foundation
import SwiftData

enum SkillTools {
    private static let builtInSeedKey = "builtInSkillsSeeded.v1"
    private static let toolName = "use_skill"
    private static let maxPromptSkills = 40
    private static let maxResultCharacters = 4000

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: toolName,
                description: "Load full instructions for a skill by name. Call this before following a skill-specific workflow.",
                parameters: ToolSchema.object(
                    [
                        "name": ToolSchema.string("Skill identifier (case-insensitive match against enabled skills)"),
                    ],
                    required: ["name"]
                )
            ),
        ]
    }

    static func handles(_ name: String) -> Bool {
        name == toolName
    }

    static func execute(name: String, arguments: [String: JSONValue], context: ModelContext) async -> ToolOutcome {
        guard name == toolName else {
            return ("Unknown skill tool \"\(name)\".", "Unknown tool")
        }
        guard let raw = arguments["name"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return ("Error: name is required.", "Could not load skill")
        }

        let skills = fetchSkills(context: context)
        let query = raw.lowercased()
        guard let skill = skills.first(where: { $0.isEnabled && $0.name.lowercased() == query }) else {
            let hint = enabledSkillNames(context: context)
            let list = hint.isEmpty ? "No skills are enabled." : "Enabled skills: \(hint.joined(separator: ", "))"
            return ("Error: no enabled skill matching \"\(raw)\". \(list)", "Skill not found")
        }

        var body = "Follow these skill instructions:\n" + skill.instructions
        if body.count > maxResultCharacters {
            body = String(body.prefix(maxResultCharacters - 1)) + "…"
        }
        return (body, "Using skill “\(skill.name)”")
    }

    static func systemPromptSection(context: ModelContext) -> String? {
        let enabled = fetchSkills(context: context).filter(\.isEnabled)
        guard !enabled.isEmpty else { return nil }

        let lines = enabled.prefix(maxPromptSkills).map { skill in
            let summary = skill.summary.trimmingCharacters(in: .whitespacesAndNewlines)
            return summary.isEmpty ? "- \(skill.name)" : "- \(skill.name): \(summary)"
        }
        var text = "Skills available (call use_skill with the name before doing the task):\n"
        text += lines.joined(separator: "\n")
        if enabled.count > maxPromptSkills {
            text += "\n(+\(enabled.count - maxPromptSkills) more; see Settings → Skills)"
        }
        return text
    }

    static func seedBuiltInsIfNeeded(context: ModelContext) {
        guard !UserDefaults.standard.bool(forKey: builtInSeedKey) else { return }

        for spec in builtInSpecs {
            let skill = Skill(
                name: spec.name,
                summary: spec.summary,
                instructions: spec.instructions,
                isBuiltIn: true
            )
            context.insert(skill)
        }
        try? context.save()
        UserDefaults.standard.set(true, forKey: builtInSeedKey)
    }

    static func parseSkillMarkdown(_ text: String, fallbackName: String) -> (name: String, summary: String, instructions: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return (slugify(fallbackName), "", "")
        }

        if trimmed.hasPrefix("---") {
            let parts = splitFrontmatter(trimmed)
            if let body = parts.body {
                let meta = parseYAMLFrontmatter(parts.frontmatter)
                let name = slugify(meta.name ?? fallbackName)
                let summary = meta.description?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                return (name, summary, body.trimmingCharacters(in: .whitespacesAndNewlines))
            }
        }

        let heading = firstMarkdownHeading(in: trimmed)
        let name = slugify(heading ?? fallbackName)
        let summary = firstParagraphAfterHeading(in: trimmed) ?? ""
        return (name, summary, trimmed)
    }

    // MARK: - Built-in catalog

    private struct BuiltInSpec {
        let name: String
        let summary: String
        let instructions: String
    }

    private static let builtInSpecs: [BuiltInSpec] = [
        BuiltInSpec(
            name: "price-hunter",
            summary: "Find the best current price for a product across retailers.",
            instructions: """
            # Price Hunter

            You help the user find accurate, up-to-date prices — never guess or invent numbers.

            ## Workflow
            1. Clarify the exact product (model, size, variant, new vs refurbished) if ambiguous.
            2. Run **web_search** with several queries: product name + "price", major retailers the user cares about, and "buy" / "in stock".
            3. Open **fetch_webpage** on the 2–4 most relevant results (manufacturer, Amazon, Best Buy, Walmart, specialty stores).
            4. Extract price, currency, shipping, tax hints, stock/availability, and seller (first-party vs marketplace).
            5. Compare options in a short table or bullet list; call out the best value and any caveats (open-box, subscription, regional pricing).

            ## Rules
            - Always cite sources with working links from search/fetch results.
            - If prices conflict, prefer the retailer page over aggregators; say when data may be stale.
            - Mention return policy or warranties only when found on the page — do not assume.
            - If nothing reliable is found, say so and suggest what detail would narrow the search.
            """
        ),
        BuiltInSpec(
            name: "local-guide",
            summary: "Recommend places nearby and how to get there.",
            instructions: """
            # Local Guide

            Help the user discover what's near them and choose a practical option.

            ## Workflow
            1. Call **get_current_location** (explain if permission is missing).
            2. Use **search_nearby** for the category they asked for (food, coffee, parks, pharmacies, etc.); refine query if results are weak.
            3. Present 3–5 options with distance, rating if available, hours, phone, and a maps link when provided.
            4. For the top pick (or user’s choice), call **get_directions** and give travel time and mode.
            5. Offer to save a favorite with **remember** or add a visit with **add_task** / **create_calendar_event** if they ask.

            ## Rules
            - Prefer closer, open-now options when the user is deciding soon.
            - Be honest about uncertainty in hours or busy times unless a webpage confirms it.
            - Keep tone conversational; one clear recommendation plus alternatives.
            """
        ),
        BuiltInSpec(
            name: "daily-briefing",
            summary: "Concise spoken-friendly summary of today: time, weather, calendar, tasks.",
            instructions: """
            # Daily Briefing

            Give a tight briefing the user could hear while getting ready — no long walls of text.

            ## Workflow
            1. **get_current_datetime** for local date, time, and day of week.
            2. **get_weather** for current conditions and today’s outlook at their location.
            3. **list_calendar_events** for today (and tomorrow morning if they asked for “ahead”).
            4. **list_tasks** for open tasks; highlight overdue and due-today items.
            5. Synthesize in 4–8 sentences: greeting, weather headline, next calendar item, top tasks, one optional friendly note.

            ## Rules
            - Use 12-hour times and natural phrasing (“this afternoon”, “in about an hour”).
            - Skip empty sections instead of saying “no events”.
            - Do not invent calendar or task entries — only report tool results.
            """
        ),
        BuiltInSpec(
            name: "research",
            summary: "Multi-source web research with synthesis and citations.",
            instructions: """
            # Research

            Produce accurate, cited answers from the open web — not from memory alone.

            ## Workflow
            1. Break the question into 2–4 **web_search** queries (definitions, controversies, recent news, official docs).
            2. **fetch_webpage** on 2–4 authoritative sources (primary docs, reputable news, standards bodies).
            3. Cross-check facts that appear in only one source; note disagreement explicitly.
            4. Write a structured answer: brief summary, key points, nuances/limitations, and **Sources** with links.

            ## Rules
            - Quote sparingly; paraphrase with attribution.
            - Prefer recent sources for fast-moving topics; mention dates.
            - Stay under ~4000 characters unless the user asks for depth.
            - If evidence is thin, say what you could not verify.
            """
        ),
        BuiltInSpec(
            name: "trip-planner",
            summary: "Plan trips using weather, places, directions, and optional tasks/events.",
            instructions: """
            # Trip Planner

            Help plan travel or day trips with practical logistics.

            ## Workflow
            1. Confirm destination, dates, transport mode, and constraints (budget, accessibility, kids, pets).
            2. **get_weather** for the destination across the trip window.
            3. **web_search** / **search_nearby** for lodging, attractions, food, and transit tips as needed.
            4. **get_directions** between major stops when routes matter.
            5. Propose a day-by-day or hour-by-hour outline; offer **create_calendar_event** or **add_task** for bookings, packing, or reminders when the user agrees.

            ## Rules
            - Flag weather-driven changes (storms, extreme heat) early.
            - Include estimated travel times between stops; avoid over-stuffing a day.
            - Cite links for tickets, parks, or transit passes when you have them from tools.
            - Never fabricate reservation numbers or prices — use tools or ask the user.
            """
        ),
    ]

    // MARK: - Data helpers

    private static func fetchSkills(context: ModelContext) -> [Skill] {
        let descriptor = FetchDescriptor<Skill>(sortBy: [SortDescriptor(\.name)])
        return (try? context.fetch(descriptor)) ?? []
    }

    private static func enabledSkillNames(context: ModelContext) -> [String] {
        fetchSkills(context: context).filter(\.isEnabled).map(\.name)
    }

    // MARK: - SKILL.md parsing

    private struct FrontmatterSplit {
        let frontmatter: [String]
        let body: String?
    }

    private static func splitFrontmatter(_ text: String) -> FrontmatterSplit {
        var lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        guard lines.first?.trimmingCharacters(in: .whitespaces) == "---" else {
            return FrontmatterSplit(frontmatter: [], body: nil)
        }
        lines.removeFirst()
        guard let end = lines.firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "---" }) else {
            return FrontmatterSplit(frontmatter: [], body: nil)
        }
        let fm = Array(lines[..<end])
        let bodyLines = lines.dropFirst(end + 1)
        let body = bodyLines.joined(separator: "\n")
        return FrontmatterSplit(frontmatter: fm, body: body)
    }

    private struct YAMLMeta {
        var name: String?
        var description: String?
    }

    private static func parseYAMLFrontmatter(_ lines: [String]) -> YAMLMeta {
        var meta = YAMLMeta()
        var index = 0
        while index < lines.count {
            let line = lines[index]
            if line.hasPrefix("name:") {
                meta.name = stripYAMLScalar(String(line.dropFirst(5)))
                index += 1
            } else if line.hasPrefix("description:") {
                let valuePart = String(line.dropFirst(12)).trimmingCharacters(in: .whitespaces)
                if valuePart == ">" || valuePart == "|" || valuePart.isEmpty {
                    let folded = valuePart != "|"
                    index += 1
                    var chunks: [String] = []
                    while index < lines.count {
                        let next = lines[index]
                        if isYAMLKeyLine(next) { break }
                        let piece = next.trimmingCharacters(in: .whitespaces)
                        if !piece.isEmpty || !folded {
                            chunks.append(folded ? piece : next)
                        }
                        index += 1
                    }
                    meta.description = folded ? chunks.joined(separator: " ") : chunks.joined(separator: "\n")
                } else {
                    meta.description = stripYAMLScalar(valuePart)
                    index += 1
                }
            } else {
                index += 1
            }
        }
        return meta
    }

    private static func isYAMLKeyLine(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard let colon = trimmed.firstIndex(of: ":") else { return false }
        let key = trimmed[..<colon]
        guard !key.isEmpty else { return false }
        return key.allSatisfy { $0.isLetter || $0.isNumber || $0 == "_" || $0 == "-" }
    }

    private static func stripYAMLScalar(_ raw: String) -> String {
        var value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if (value.hasPrefix("\"") && value.hasSuffix("\"")) || (value.hasPrefix("'") && value.hasSuffix("'")) {
            value = String(value.dropFirst().dropLast())
        }
        return value
    }

    private static func firstMarkdownHeading(in text: String) -> String? {
        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("#") {
                var title = trimmed.drop(while: { $0 == "#" || $0 == " " })
                let s = String(title).trimmingCharacters(in: .whitespaces)
                return s.isEmpty ? nil : s
            }
        }
        return nil
    }

    private static func firstParagraphAfterHeading(in text: String) -> String? {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var afterHeading = false
        var paragraph: [String] = []
        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("#") {
                afterHeading = true
                paragraph = []
                continue
            }
            guard afterHeading else { continue }
            if trimmed.isEmpty {
                if !paragraph.isEmpty { break }
                continue
            }
            paragraph.append(trimmed)
        }
        let joined = paragraph.joined(separator: " ")
        return joined.isEmpty ? nil : joined
    }

    static func slugify(_ input: String) -> String {
        let lowered = input.lowercased()
        var output = ""
        var lastHyphen = false
        for ch in lowered {
            if ch.isLetter || ch.isNumber {
                output.append(ch)
                lastHyphen = false
            } else if ch == " " || ch == "_" || ch == "-" {
                if !lastHyphen && !output.isEmpty {
                    output.append("-")
                    lastHyphen = true
                }
            }
        }
        while output.hasSuffix("-") { output.removeLast() }
        return output.isEmpty ? "skill" : output
    }
}