import Foundation
import SwiftData

struct ToolRegistry {
  private static func objectSchema(props: [String: JSONValue], required: [String] = []) -> JSONValue {
    JSONValue.object([
      "type": .string("object"),
      "properties": .object(props),
      "required": .array(required.map { .string($0) }),
    ])
  }

  /// Every tool the model can call: built-ins, device/web abilities, skills and plugin (MCP) tools.
  static func allDefinitions(context: ModelContext) async -> [OllamaTool] {
    coreDefinitions()
      + LocationTools.definitions
      + WebTools.definitions
      + UtilityTools.definitions
      + SupportTools.definitions
      + SkillTools.definitions
      + (await PluginTools.shared.definitions(context: context))
  }

  static func coreDefinitions() -> [OllamaTool] {
    return [
      OllamaTool(
        name: "add_task",
        description: "Create a new task or reminder for the user.",
        parameters: objectSchema(props: [
          "title": .object(["type": .string("string"), "description": .string("Short task title")]),
          "notes": .object(["type": .string("string"), "description": .string("Optional extra details")]),
          "due": .object([
            "type": .string("string"),
            "description": .string("Due date/time as ISO-8601 or natural language like \"tomorrow 9am\""),
          ]),
          "priority": .object([
            "type": .string("string"),
            "enum": .array([.string("low"), .string("normal"), .string("high")]),
            "description": .string("Task priority"),
          ]),
        ], required: ["title"])
      ),
      OllamaTool(
        name: "list_tasks",
        description: "List the user's tasks.",
        parameters: objectSchema(props: [
          "include_completed": .object([
            "type": .string("boolean"),
            "description": .string("Include completed tasks (default false)"),
          ]),
        ])
      ),
      OllamaTool(
        name: "complete_task",
        description: "Mark a task complete by title or ID.",
        parameters: objectSchema(props: [
          "title_or_id": .object([
            "type": .string("string"),
            "description": .string("Task title (partial match) or UUID"),
          ]),
        ], required: ["title_or_id"])
      ),
      OllamaTool(
        name: "delete_task",
        description: "Delete a task by title or ID.",
        parameters: objectSchema(props: [
          "title_or_id": .object([
            "type": .string("string"),
            "description": .string("Task title (partial match) or UUID"),
          ]),
        ], required: ["title_or_id"])
      ),
      OllamaTool(
        name: "remember",
        description: "Save a durable fact about the user to long-term memory.",
        parameters: objectSchema(props: [
          "fact": .object([
            "type": .string("string"),
            "description": .string("The fact to remember"),
          ]),
        ], required: ["fact"])
      ),
      OllamaTool(
        name: "forget",
        description: "Remove a memory by content or ID.",
        parameters: objectSchema(props: [
          "fact_or_id": .object([
            "type": .string("string"),
            "description": .string("Memory text (partial match) or UUID"),
          ]),
        ], required: ["fact_or_id"])
      ),
      OllamaTool(
        name: "list_memories",
        description: "List all stored memories about the user.",
        parameters: objectSchema(props: [:])
      ),
      OllamaTool(
        name: "get_current_datetime",
        description: "Get the current date and time in the user's locale.",
        parameters: objectSchema(props: [:])
      ),
    ]
  }

  func execute(_ call: OllamaToolCall, context: ModelContext) async -> (result: String, activity: String) {
    let name = call.function.name
    let args = call.function.arguments
    if LocationTools.handles(name) { return await LocationTools.execute(name: name, arguments: args) }
    if WebTools.handles(name) { return await WebTools.execute(name: name, arguments: args) }
    if UtilityTools.handles(name) { return await UtilityTools.execute(name: name, arguments: args, context: context) }
    if SupportTools.handles(name) { return await SupportTools.execute(name: name, arguments: args, context: context) }
    if SkillTools.handles(name) { return await SkillTools.execute(name: name, arguments: args, context: context) }
    if PluginTools.shared.handles(name) {
      return await PluginTools.shared.execute(name: name, arguments: args, context: context)
    }
    switch name {
    case "add_task":
      return await addTask(args, context: context)
    case "list_tasks":
      return listTasks(args, context: context)
    case "complete_task":
      return await completeTask(args, context: context)
    case "delete_task":
      return deleteTask(args, context: context)
    case "remember":
      return remember(args, context: context)
    case "forget":
      return forget(args, context: context)
    case "list_memories":
      return listMemories(context: context)
    case "get_current_datetime":
      return getCurrentDateTime()
    default:
      return ("Unknown tool \"\(name)\".", "Unknown tool")
    }
  }

  // MARK: - Task tools

  private func addTask(_ args: [String: JSONValue], context: ModelContext) async -> (String, String) {
    guard let title = args["title"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !title.isEmpty else {
      return ("Error: title is required.", "Could not add task")
    }
    let notes = args["notes"]?.stringValue ?? ""
    let priority = TaskPriority(rawValue: args["priority"]?.stringValue ?? "normal") ?? .normal
    var dueDate: Date?
    if let dueStr = args["due"]?.stringValue, !dueStr.isEmpty {
      dueDate = parseDate(dueStr)
      if dueDate == nil {
        return ("Error: could not parse due date \"\(dueStr)\".", "Could not add task")
      }
    }

    let task = TaskItem(title: title, notes: notes, dueDate: dueDate, priority: priority)
    context.insert(task)
    try? context.save()
    await TaskReminderScheduler.schedule(task)

    let duePart = dueDate.map { " · due \(formatShortDate($0))" } ?? ""
    let activity = "Added task “\(title)”\(duePart)"
    return (taskJSON(task), activity)
  }

  private func listTasks(_ args: [String: JSONValue], context: ModelContext) -> (String, String) {
    let includeCompleted = args["include_completed"]?.boolValue ?? false
    let descriptor = FetchDescriptor<TaskItem>(sortBy: [SortDescriptor(\.createdAt)])
    guard let tasks = try? context.fetch(descriptor) else {
      return ("Error: could not fetch tasks.", "Listed tasks")
    }
    let filtered = tasks.filter { includeCompleted || !$0.isCompleted }
    if filtered.isEmpty {
      return ("No tasks found.", "Listed tasks")
    }
    let lines = filtered.map { taskLine($0) }
    return (lines.joined(separator: "\n"), "Listed \(filtered.count) task\(filtered.count == 1 ? "" : "s")")
  }

  private func completeTask(_ args: [String: JSONValue], context: ModelContext) async -> (String, String) {
    guard let query = args["title_or_id"]?.stringValue, !query.isEmpty else {
      return ("Error: title_or_id is required.", "Could not complete task")
    }
    guard let task = findTask(query, context: context) else {
      return ("Error: no task matching \"\(query)\".", "Could not complete task")
    }
    if task.isCompleted {
      return ("Task \"\(task.title)\" is already completed.", "Task already done")
    }
    task.isCompleted = true
    task.completedAt = Date()
    TaskReminderScheduler.cancel(task)
    try? context.save()
    return ("Completed task \"\(task.title)\".", "Completed task “\(task.title)”")
  }

  private func deleteTask(_ args: [String: JSONValue], context: ModelContext) -> (String, String) {
    guard let query = args["title_or_id"]?.stringValue, !query.isEmpty else {
      return ("Error: title_or_id is required.", "Could not delete task")
    }
    guard let task = findTask(query, context: context) else {
      return ("Error: no task matching \"\(query)\".", "Could not delete task")
    }
    let title = task.title
    TaskReminderScheduler.cancel(task)
    context.delete(task)
    try? context.save()
    return ("Deleted task \"\(title)\".", "Deleted task “\(title)”")
  }

  // MARK: - Memory tools

  private func remember(_ args: [String: JSONValue], context: ModelContext) -> (String, String) {
    guard let fact = args["fact"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !fact.isEmpty else {
      return ("Error: fact is required.", "Could not remember")
    }
    let normalized = fact.lowercased()
    let existing = (try? context.fetch(FetchDescriptor<MemoryItem>())) ?? []
    if existing.contains(where: { $0.content.lowercased() == normalized }) {
      return ("Already remembered: \(fact)", "Already remembered")
    }
    let item = MemoryItem(content: fact)
    context.insert(item)
    try? context.save()
    let preview = fact.count > 50 ? String(fact.prefix(50)) + "…" : fact
    return ("Remembered: \(fact)", "Remembered “\(preview)”")
  }

  private func forget(_ args: [String: JSONValue], context: ModelContext) -> (String, String) {
    guard let query = args["fact_or_id"]?.stringValue, !query.isEmpty else {
      return ("Error: fact_or_id is required.", "Could not forget")
    }
    guard let item = findMemory(query, context: context) else {
      return ("Error: no memory matching \"\(query)\".", "Could not forget")
    }
    let preview = item.content.count > 40 ? String(item.content.prefix(40)) + "…" : item.content
    context.delete(item)
    try? context.save()
    return ("Forgot: \(item.content)", "Forgot “\(preview)”")
  }

  private func listMemories(context: ModelContext) -> (String, String) {
    let descriptor = FetchDescriptor<MemoryItem>(sortBy: [SortDescriptor(\.createdAt)])
    guard let items = try? context.fetch(descriptor) else {
      return ("Error: could not fetch memories.", "Listed memories")
    }
    if items.isEmpty {
      return ("No memories stored.", "Listed memories")
    }
    let lines = items.map { "- \($0.content) (id: \($0.id.uuidString))" }
    return (lines.joined(separator: "\n"), "Listed \(items.count) memor\(items.count == 1 ? "y" : "ies")")
  }

  private func getCurrentDateTime() -> (String, String) {
    let now = Date()
    let formatted = now.formatted(date: .complete, time: .shortened)
    return (formatted, "Checked current time")
  }

  // MARK: - Helpers

  private func findTask(_ query: String, context: ModelContext) -> TaskItem? {
    let descriptor = FetchDescriptor<TaskItem>()
    guard let tasks = try? context.fetch(descriptor) else { return nil }
    let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
    if let uuid = UUID(uuidString: trimmed) {
      if let match = tasks.first(where: { $0.id == uuid }) { return match }
    }
    let lowered = trimmed.lowercased()
    return tasks.first { $0.title.lowercased().contains(lowered) || lowered.contains($0.title.lowercased()) }
  }

  private func findMemory(_ query: String, context: ModelContext) -> MemoryItem? {
    let descriptor = FetchDescriptor<MemoryItem>()
    guard let items = try? context.fetch(descriptor) else { return nil }
    let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
    if let uuid = UUID(uuidString: trimmed) {
      if let match = items.first(where: { $0.id == uuid }) { return match }
    }
    let lowered = trimmed.lowercased()
    return items.first { $0.content.lowercased().contains(lowered) }
  }

  nonisolated private func parseDate(_ input: String) -> Date? {
    let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
    let iso = ISO8601DateFormatter()
    iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = iso.date(from: trimmed) { return date }
    iso.formatOptions = [.withInternetDateTime]
    if let date = iso.date(from: trimmed) { return date }

    // Local models often omit the time zone; treat those as local time.
    let local = DateFormatter()
    local.locale = Locale(identifier: "en_US_POSIX")
    local.timeZone = .current
    for format in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm", "yyyy-MM-dd"] {
      local.dateFormat = format
      if let date = local.date(from: trimmed) { return date }
    }

    let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.date.rawValue)
    let range = NSRange(trimmed.startIndex..., in: trimmed)
    if let match = detector?.firstMatch(in: trimmed, options: [], range: range),
       let date = match.date {
      return date
    }
    return nil
  }

  private func formatShortDate(_ date: Date) -> String {
    let cal = Calendar.current
    if cal.isDateInToday(date) {
      return "Today \(date.formatted(date: .omitted, time: .shortened))"
    }
    if cal.isDateInTomorrow(date) {
      return "Tomorrow \(date.formatted(date: .omitted, time: .shortened))"
    }
    return date.formatted(.dateTime.weekday(.abbreviated).hour().minute())
  }

  private func taskJSON(_ task: TaskItem) -> String {
    var parts = [
      "id: \(task.id.uuidString)",
      "title: \(task.title)",
      "priority: \(task.priority.rawValue)",
      "completed: \(task.isCompleted)",
    ]
    if !task.notes.isEmpty { parts.append("notes: \(task.notes)") }
    if let due = task.dueDate { parts.append("due: \(due.formatted(date: .abbreviated, time: .shortened))") }
    return parts.joined(separator: ", ")
  }

  private func taskLine(_ task: TaskItem) -> String {
    var line = task.isCompleted ? "✓ " : "○ "
    line += task.title
    if let due = task.dueDate {
      line += " (due \(due.formatted(date: .abbreviated, time: .shortened)))"
    }
    line += " [\(task.priority.rawValue)]"
    line += " id:\(task.id.uuidString)"
    return line
  }
}