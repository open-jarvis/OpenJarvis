import EventKit
import Foundation
import SwiftData

enum UtilityTools {
    static let toolNames: Set<String> = [
        "calculate",
        "list_calendar_events",
        "create_calendar_event",
        "search_past_chats",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "calculate",
                description:
                    "Evaluate a math expression (+, -, *, /, %, ^, parentheses, unary minus; functions sqrt, abs, round, floor, ceil, ln, log, sin, cos, tan; constants pi and e). Supports phrases like \"15% of 80\".",
                parameters: ToolSchema.object([
                    "expression": ToolSchema.string("Arithmetic expression to evaluate"),
                ], required: ["expression"])
            ),
            OllamaTool(
                name: "list_calendar_events",
                description: "List upcoming calendar events from the user's calendars.",
                parameters: ToolSchema.object([
                    "days": ToolSchema.number("How many days ahead to include (default 7)"),
                    "start": ToolSchema.string("Range start as ISO-8601 or common date/time string (default: now)"),
                ])
            ),
            OllamaTool(
                name: "create_calendar_event",
                description: "Create a new event on the user's default calendar.",
                parameters: ToolSchema.object([
                    "title": ToolSchema.string("Event title"),
                    "start": ToolSchema.string("Start date/time (ISO-8601, yyyy-MM-dd, or natural language)"),
                    "end": ToolSchema.string("End date/time (default: start + 1 hour)"),
                    "location": ToolSchema.string("Location"),
                    "notes": ToolSchema.string("Notes or description"),
                    "all_day": ToolSchema.boolean("Whether this is an all-day event"),
                ], required: ["title", "start"])
            ),
            OllamaTool(
                name: "search_past_chats",
                description:
                    "Search earlier Nexus conversations (including imported chats) for messages matching a query.",
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("Text to search for (case-insensitive)"),
                    "limit": ToolSchema.number("Max conversations to return (default 8)"),
                ], required: ["query"])
            ),
        ]
    }

    static func handles(_ name: String) -> Bool {
        toolNames.contains(name)
    }

    static func execute(name: String, arguments: [String: JSONValue], context: ModelContext) async -> ToolOutcome {
        switch name {
        case "calculate":
            return calculate(arguments)
        case "list_calendar_events":
            return await listCalendarEvents(arguments)
        case "create_calendar_event":
            return await createCalendarEvent(arguments)
        case "search_past_chats":
            return searchPastChats(arguments, context: context)
        default:
            return ("Unknown utility tool \"\(name)\".", "Unknown tool")
        }
    }

    // MARK: - calculate

    private static func calculate(_ args: [String: JSONValue]) -> ToolOutcome {
        guard let raw = args["expression"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return ("Error: expression is required.", "Could not calculate")
        }
        let preprocessed = preprocessPercentOf(raw)
        switch ExpressionParser.evaluate(preprocessed) {
        case .success(let value):
            let formatted = formatCalculatedNumber(value)
            return (formatted, "Calculated \(formatted)")
        case .failure(let message):
            return ("Error: \(message)", "Could not calculate")
        }
    }

    nonisolated private static func preprocessPercentOf(_ input: String) -> String {
        guard let regex = try? NSRegularExpression(
            pattern: #"(\d+(?:\.\d+)?)\s*%\s*of\s*(\d+(?:\.\d+)?)"#,
            options: .caseInsensitive
        ) else { return input }
        let ns = input as NSString
        let full = NSRange(location: 0, length: ns.length)
        var result = input
        let matches = regex.matches(in: input, options: [], range: full).reversed()
        for match in matches {
            guard match.numberOfRanges == 3,
                  let pctR = Range(match.range(at: 1), in: input),
                  let baseR = Range(match.range(at: 2), in: input),
                  let wholeR = Range(match.range(at: 0), in: input)
            else { continue }
            let pct = String(input[pctR])
            let base = String(input[baseR])
            let replacement = "(\(pct)/100*\(base))"
            result.replaceSubrange(wholeR, with: replacement)
        }
        return result
    }

    nonisolated private static func formatCalculatedNumber(_ value: Double) -> String {
        guard value.isFinite else { return "Result is not a finite number." }
        if abs(value) < 1e-15 { return "0" }
        let roundedInt = value.rounded()
        if abs(value - roundedInt) < 1e-9, abs(roundedInt) <= 9_007_199_254_740_992 {
            return String(Int(roundedInt))
        }
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.usesSignificantDigits = true
        formatter.minimumSignificantDigits = 1
        formatter.maximumSignificantDigits = 10
        formatter.locale = Locale.current
        if let s = formatter.string(from: NSNumber(value: value)) { return s }
        return String(value)
    }

    // MARK: - Calendar

    private static let calendarDeniedMessage =
        "Error: Calendar access was denied. Open Settings → Nexus and allow Full Calendar Access, then try again."

    private static func listCalendarEvents(_ args: [String: JSONValue]) async -> ToolOutcome {
        let store = EKEventStore()
        let granted = await requestCalendarAccess(store)
        guard granted else {
            return (calendarDeniedMessage, "Calendar access needed")
        }

        let days = max(1, min(args["days"]?.doubleValue ?? 7, 90))
        let rangeStart: Date
        if let startStr = args["start"]?.stringValue, !startStr.isEmpty {
            guard let parsed = parseLenientDate(startStr) else {
                return ("Error: could not parse start date \"\(startStr)\".", "Listed calendar")
            }
            rangeStart = parsed
        } else {
            rangeStart = Date()
        }
        let rangeEnd = Calendar.current.date(byAdding: .day, value: Int(days), to: rangeStart) ?? rangeStart

        let predicate = store.predicateForEvents(withStart: rangeStart, end: rangeEnd, calendars: nil)
        let events = store.events(matching: predicate).sorted { $0.startDate < $1.startDate }

        if events.isEmpty {
            return ("No events between \(formatEventWhen(rangeStart, allDay: false)) and \(formatEventWhen(rangeEnd, allDay: false)).", "Listed calendar events")
        }

        let lines = events.prefix(50).map { eventLine($0) }
        var result = lines.joined(separator: "\n")
        if events.count > 50 {
            result += "\n… and \(events.count - 50) more."
        }
        return (result, "Listed \(events.count) calendar event\(events.count == 1 ? "" : "s")")
    }

    private static func createCalendarEvent(_ args: [String: JSONValue]) async -> ToolOutcome {
        guard let title = args["title"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
            return ("Error: title is required.", "Could not add event")
        }
        guard let startStr = args["start"]?.stringValue, !startStr.isEmpty else {
            return ("Error: start is required.", "Could not add event")
        }
        guard let start = parseLenientDate(startStr) else {
            return ("Error: could not parse start \"\(startStr)\".", "Could not add event")
        }

        let allDay = args["all_day"]?.boolValue ?? false
        let end: Date
        if let endStr = args["end"]?.stringValue, !endStr.isEmpty {
            guard let parsedEnd = parseLenientDate(endStr) else {
                return ("Error: could not parse end \"\(endStr)\".", "Could not add event")
            }
            end = parsedEnd
        } else {
            end = allDay
                ? (Calendar.current.date(byAdding: .day, value: 1, to: Calendar.current.startOfDay(for: start)) ?? start)
                : (Calendar.current.date(byAdding: .hour, value: 1, to: start) ?? start)
        }

        let store = EKEventStore()
        let granted = await requestCalendarAccess(store)
        guard granted else {
            return (calendarDeniedMessage, "Calendar access needed")
        }

        guard let calendar = store.defaultCalendarForNewEvents else {
            return ("Error: no default calendar available.", "Could not add event")
        }

        let event = EKEvent(eventStore: store)
        event.calendar = calendar
        event.title = title
        event.startDate = allDay ? Calendar.current.startOfDay(for: start) : start
        event.endDate = allDay ? end : end
        event.isAllDay = allDay
        if let location = args["location"]?.stringValue, !location.isEmpty { event.location = location }
        if let notes = args["notes"]?.stringValue, !notes.isEmpty { event.notes = notes }

        do {
            try store.save(event, span: .thisEvent, commit: true)
        } catch {
            return ("Error: could not save event (\(error.localizedDescription)).", "Could not add event")
        }

        let when = formatEventWhen(event.startDate, allDay: allDay)
        let activity = "Added “\(title)” to your calendar · \(when)"
        return ("Created event “\(title)” starting \(when).", activity)
    }

    private static func requestCalendarAccess(_ store: EKEventStore) async -> Bool {
        let status = EKEventStore.authorizationStatus(for: .event)
        switch status {
        case .fullAccess, .authorized:
            return true
        case .denied, .restricted, .writeOnly:
            return false
        case .notDetermined:
            do {
                return try await store.requestFullAccessToEvents()
            } catch {
                return false
            }
        @unknown default:
            return false
        }
    }

    private static func eventLine(_ event: EKEvent) -> String {
        let when: String
        if event.isAllDay {
            when = formatEventWhen(event.startDate, allDay: true)
        } else {
            when =
                "\(formatEventWhen(event.startDate, allDay: false)) – \(formatEventWhen(event.endDate, allDay: false))"
        }
        var parts = ["• \(event.title ?? "(No title)")", when]
        if let loc = event.location, !loc.isEmpty { parts.append("📍 \(loc)") }
        if let cal = event.calendar?.title, !cal.isEmpty { parts.append("[\(cal)]") }
        if event.isAllDay { parts.append("(all day)") }
        return parts.joined(separator: " · ")
    }

    private static func formatEventWhen(_ date: Date, allDay: Bool) -> String {
        if allDay {
            return date.formatted(date: .abbreviated, time: .omitted)
        }
        return date.formatted(date: .abbreviated, time: .shortened)
    }

    nonisolated private static func parseLenientDate(_ input: String) -> Date? {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = iso.date(from: trimmed) { return date }
        iso.formatOptions = [.withInternetDateTime]
        if let date = iso.date(from: trimmed) { return date }

        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX")
        local.timeZone = .current
        for format in [
            "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm", "yyyy-MM-dd",
        ] {
            local.dateFormat = format
            if let date = local.date(from: trimmed) { return date }
        }

        let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.date.rawValue)
        let range = NSRange(trimmed.startIndex..., in: trimmed)
        if let match = detector?.firstMatch(in: trimmed, options: [], range: range), let date = match.date {
            return date
        }
        return nil
    }

    // MARK: - Past chats

    private static func searchPastChats(_ args: [String: JSONValue], context: ModelContext) -> ToolOutcome {
        guard let query = args["query"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !query.isEmpty
        else {
            return ("Error: query is required.", "Could not search chats")
        }
        let limit = max(1, min(Int(args["limit"]?.doubleValue ?? 8), 25))
        let needle = query

        let predicate = #Predicate<Message> { message in
            message.content.localizedStandardContains(needle)
        }
        var descriptor = FetchDescriptor<Message>(predicate: predicate, sortBy: [SortDescriptor(\.createdAt, order: .reverse)])
        descriptor.fetchLimit = 200

        guard let messages = try? context.fetch(descriptor) else {
            return ("Error: could not search messages.", "Could not search chats")
        }
        if messages.isEmpty {
            return ("No past messages matching \"\(query)\".", "Searched past chats for “\(query)”")
        }

        var grouped: [UUID: (conversation: Conversation, message: Message)] = [:]
        for message in messages {
            guard let conversation = message.conversation else { continue }
            if grouped[conversation.id] == nil {
                grouped[conversation.id] = (conversation, message)
            }
        }

        let sortedGroups = grouped.values.sorted { $0.message.createdAt > $1.message.createdAt }
        let selected = sortedGroups.prefix(limit)

        let lines: [String] = selected.map { pair in
            let conv = pair.conversation
            let msg = pair.message
            let title = conv.title.isEmpty ? "Untitled chat" : conv.title
            let date = msg.createdAt.formatted(date: .abbreviated, time: .shortened)
            let snippet = centeredSnippet(msg.content, query: query)
            return "[\(title)] · \(date) · \(msg.role.rawValue)\n\(snippet)"
        }

        let result = lines.joined(separator: "\n\n")
        let trimmedResult = result.count > 4000 ? String(result.prefix(3997)) + "…" : result
        return (trimmedResult, "Searched past chats for “\(query)”")
    }

    nonisolated private static func centeredSnippet(_ content: String, query: String, maxLength: Int = 240) -> String {
        guard !content.isEmpty else { return "" }
        let lowered = content.lowercased()
        let q = query.lowercased()
        guard let range = lowered.range(of: q) else {
            return ellipsisTrim(content, maxLength: maxLength)
        }
        let matchStart = content.distance(from: content.startIndex, to: range.lowerBound)
        let matchEnd = content.distance(from: content.startIndex, to: range.upperBound)
        let matchMid = (matchStart + matchEnd) / 2
        let half = maxLength / 2
        var start = max(0, matchMid - half)
        var end = min(content.count, start + maxLength)
        if end - start < maxLength { start = max(0, end - maxLength) }

        let startIdx = content.index(content.startIndex, offsetBy: start)
        let endIdx = content.index(content.startIndex, offsetBy: end)
        var slice = String(content[startIdx..<endIdx])
        if start > 0 { slice = "…" + slice }
        if end < content.count { slice += "…" }
        return slice
    }

    nonisolated private static func ellipsisTrim(_ text: String, maxLength: Int) -> String {
        guard text.count > maxLength else { return text }
        return String(text.prefix(maxLength - 1)) + "…"
    }
}

// MARK: - Recursive-descent calculator (no NSExpression)

private enum ExpressionParser {
    enum Result {
        case success(Double)
        case failure(String)
    }

  private enum Token {
    case number(Double)
    case identifier(String)
    case op(Character)
    case lparen
    case rparen
    case end
  }

  private struct Lexer {
    private let chars: [Character]
    private var index = 0

    init(_ input: String) {
      chars = Array(input)
    }

    mutating func nextToken() -> Token? {
      skipWhitespace()
      guard index < chars.count else { return .end }
      let c = chars[index]

      if c.isNumber || (c == "." && index + 1 < chars.count && chars[index + 1].isNumber) {
        return .number(readNumber())
      }
      if c.isLetter {
        return .identifier(readIdentifier())
      }
      if "+-*/%^(),".contains(c) {
        index += 1
        switch c {
        case "(": return .lparen
        case ")": return .rparen
        default: return .op(c)
        }
      }
      return nil
    }

    private mutating func skipWhitespace() {
      while index < chars.count, chars[index].isWhitespace { index += 1 }
    }

    private mutating func readNumber() -> Double {
      var s = ""
      while index < chars.count, chars[index].isNumber || chars[index] == "." {
        s.append(chars[index])
        index += 1
      }
      return Double(s) ?? 0
    }

    private mutating func readIdentifier() -> String {
      var s = ""
      while index < chars.count, chars[index].isLetter {
        s.append(chars[index])
        index += 1
      }
      return s
    }
  }

  private class Parser {
    private var lexer: Lexer
    private var current: Token = .end
  private var previousWasValue = false

    init(_ input: String) {
      lexer = Lexer(input)
      advance()
    }

    private func advance() {
      if case .op(let ch) = current, "+-*/%^".contains(ch) {
        previousWasValue = false
      } else if case .rparen = current {
        previousWasValue = true
      } else if case .number = current {
        previousWasValue = true
      } else if case .identifier = current {
        previousWasValue = true
      }
      if let token = lexer.nextToken() {
        current = token
      } else {
        current = .end
      }
    }

    func parse() -> Result {
      guard case .success(let value) = parseExpression() else {
        return failure("Invalid expression")
      }
      switch current {
      case .end:
        return .success(value)
      case .op:
        return failure("Unexpected trailing input")
      default:
        return failure("Unexpected trailing input")
      }
    }

    private func parseExpression() -> Result {
      parseAddSub()
    }

    private func parseAddSub() -> Result {
      guard case .success(var left) = parseMulDivMod() else { return failure("Expected term") }
      while true {
        guard case .op(let ch) = current, ch == "+" || ch == "-" else { break }
        advance()
        guard case .success(let right) = parseMulDivMod() else { return failure("Expected term after \(ch)") }
        left = ch == "+" ? left + right : left - right
      }
      return .success(left)
    }

    private func parseMulDivMod() -> Result {
      guard case .success(var left) = parsePower() else { return failure("Expected factor") }
      while true {
        guard case .op(let ch) = current, ch == "*" || ch == "/" || ch == "%" else { break }
        advance()
        guard case .success(let right) = parsePower() else { return failure("Expected factor after \(ch)") }
        switch ch {
        case "*": left *= right
        case "/":
          if abs(right) < 1e-15 { return failure("Division by zero") }
          left /= right
        case "%":
          if abs(right) < 1e-15 { return failure("Modulo by zero") }
          left = left.truncatingRemainder(dividingBy: right)
        default: break
        }
      }
      return .success(left)
    }

    private func parsePower() -> Result {
      guard case .success(let left) = parseUnary() else { return failure("Expected value") }
      if case .op("^") = current {
        advance()
        guard case .success(let right) = parsePower() else { return failure("Expected exponent") }
        return .success(pow(left, right))
      }
      return .success(left)
    }

    private func parseUnary() -> Result {
      if case .op("-") = current {
        advance()
        guard case .success(let v) = parseUnary() else { return failure("Expected value after minus") }
        return .success(-v)
      }
      return parsePrimary()
    }

    private func parsePrimary() -> Result {
      switch current {
      case .number(let n):
        advance()
        return .success(n)
      case .lparen:
        advance()
        guard case .success(let v) = parseExpression() else { return failure("Expected expression in parentheses") }
        guard case .rparen = current else { return failure("Missing closing parenthesis") }
        advance()
        return .success(v)
      case .identifier(let name):
        return parseIdentifier(name)
      case .op(let ch) where ch == "+" && !previousWasValue:
        advance()
        return parseUnary()
      default:
        return failure("Unexpected token")
      }
    }

    private func parseIdentifier(_ name: String) -> Result {
      let lower = name.lowercased()
      if let constant = Self.constants[lower] {
        advance()
        return .success(constant)
      }
      if Self.functions.contains(lower) {
        advance()
        guard case .lparen = current else { return failure("Expected ( after function \(name)") }
        advance()
        guard case .success(let arg) = parseExpression() else { return failure("Expected argument to \(name)") }
        guard case .rparen = current else { return failure("Missing ) after \(name)") }
        advance()
        return applyFunction(lower, arg)
      }
      return failure("Unknown identifier \"\(name)\"")
    }

    private func applyFunction(_ name: String, _ x: Double) -> Result {
      switch name {
      case "sqrt":
        guard x >= 0 else { return failure("sqrt domain error") }
        return .success(sqrt(x))
      case "abs": return .success(abs(x))
      case "round": return .success(x.rounded())
      case "floor": return .success(floor(x))
      case "ceil": return .success(ceil(x))
      case "ln":
        guard x > 0 else { return failure("ln domain error") }
        return .success(log(x))
      case "log":
        guard x > 0 else { return failure("log domain error") }
        return .success(log10(x))
      case "sin": return .success(sin(x))
      case "cos": return .success(cos(x))
      case "tan": return .success(tan(x))
      default: return failure("Unknown function")
      }
    }

    private static let constants: [String: Double] = [
      "pi": .pi,
      "e": M_E,
    ]

    private static let functions: Set<String> = [
      "sqrt", "abs", "round", "floor", "ceil", "ln", "log", "sin", "cos", "tan",
    ]

    private func failure(_ message: String) -> Result {
      .failure(message)
    }
  }

  static func evaluate(_ input: String) -> Result {
    let parser = Parser(input)
    return parser.parse()
  }
}