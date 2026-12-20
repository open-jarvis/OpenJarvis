import Foundation
import SwiftData

enum SupportTools {
    static let toolNames: Set<String> = [
        "log_care",
        "get_care_status",
        "start_focus",
        "stop_focus",
        "get_focus_status",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "log_care",
                description: "Log that the user had water, food, a bathroom break, a rest break, or took meds.",
                parameters: ToolSchema.object([
                    "type": ToolSchema.string(
                        "Care event type",
                        enum: CareType.allCases.map(\.rawValue)
                    ),
                ], required: ["type"])
            ),
            OllamaTool(
                name: "get_care_status",
                description: "Get when the user last logged each care type and what is overdue.",
                parameters: ToolSchema.object([:])
            ),
            OllamaTool(
                name: "start_focus",
                description: "Start a timed focus session on a subject to help avoid hyperfocus drift.",
                parameters: ToolSchema.object([
                    "subject": ToolSchema.string("What they are working on"),
                    "budget_minutes": ToolSchema.number("Planned minutes (e.g. 25, 50, 90)"),
                ], required: ["subject", "budget_minutes"])
            ),
            OllamaTool(
                name: "stop_focus",
                description: "End the active focus session.",
                parameters: ToolSchema.object([:])
            ),
            OllamaTool(
                name: "get_focus_status",
                description: "Get the active focus session and today's minutes per subject.",
                parameters: ToolSchema.object([:])
            ),
        ]
    }

    static func handles(_ name: String) -> Bool {
        toolNames.contains(name)
    }

    @MainActor
    static func execute(name: String, arguments: [String: JSONValue], context: ModelContext) async -> ToolOutcome {
        switch name {
        case "log_care":
            return logCare(arguments, context: context)
        case "get_care_status":
            return getCareStatus(context: context)
        case "start_focus":
            return await startFocus(arguments, context: context)
        case "stop_focus":
            return await stopFocus(context: context)
        case "get_focus_status":
            return getFocusStatus(context: context)
        default:
            return ("Unknown support tool \"\(name)\".", "Unknown tool")
        }
    }

  private static func logCare(_ args: [String: JSONValue], context: ModelContext) -> ToolOutcome {
        guard let raw = args["type"]?.stringValue, let type = CareType.from(raw) else {
            return ("Error: type must be water, food, bathroom, break, or meds.", "Could not log care")
        }
        CareService.log(type: type, context: context)
        return ("Logged \(type.label.lowercased()) at \(Date().formatted(date: .omitted, time: .shortened)).", "Logged \(type.label)")
    }

    private static func getCareStatus(context: ModelContext) -> ToolOutcome {
        let settings = AppSettings.shared
        let last = CareService.lastPerType(context: context)
        var lines: [String] = []
        for type in CareType.allCases {
            let when = last[type].map { CareService.relativeAge(since: $0) } ?? "never"
            lines.append("\(type.rawValue): last \(when)")
        }
        let due = CareService.dueItems(settings: settings, context: context)
        if !due.isEmpty {
            lines.append("Overdue:")
            for item in due {
                lines.append("- \(item.type.rawValue): \(item.minutesOverdue)m (\(item.message))")
            }
        } else {
            lines.append("Nothing overdue right now.")
        }
        return (lines.joined(separator: "\n"), "Checked care status")
    }

    private static func startFocus(_ args: [String: JSONValue], context: ModelContext) async -> ToolOutcome {
        guard let subject = args["subject"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !subject.isEmpty else {
            return ("Error: subject is required.", "Could not start focus")
        }
        let budget = Int(args["budget_minutes"]?.doubleValue ?? 0)
        guard budget > 0 else {
            return ("Error: budget_minutes must be positive.", "Could not start focus")
        }
        guard let session = await FocusService.start(subject: subject, budgetMinutes: budget, context: context) else {
            return ("Error: could not start focus.", "Could not start focus")
        }
        await TimeChimeService.refreshIfEnabled()
        return (
            "Started focus on \"\(session.subject)\" for \(session.budgetMinutes) minutes.",
            "Focus started on “\(session.subject)”"
        )
    }

    private static func stopFocus(context: ModelContext) async -> ToolOutcome {
        guard let active = FocusService.activeSession(context: context) else {
            return ("No active focus session.", "No focus session")
        }
        let subject = active.subject
        let mins = active.elapsedMinutes
        await FocusService.stop(context: context)
        await TimeChimeService.refreshIfEnabled()
        return ("Stopped focus on \"\(subject)\" after \(mins) minutes.", "Stopped focus on “\(subject)”")
    }

    private static func getFocusStatus(context: ModelContext) -> ToolOutcome {
        if let active = FocusService.activeSession(context: context) {
            let line = "Active: \"\(active.subject)\" \(active.elapsedMinutes)/\(active.budgetMinutes) min."
            let today = FocusService.todayMinutesBySubject(context: context)
            let todayLines = today.map { "- \($0.subject): \($0.minutes) min" }
            var result = line
            if !todayLines.isEmpty {
                result += "\nToday:\n" + todayLines.joined(separator: "\n")
            }
            return (result, "Checked focus status")
        }
        let today = FocusService.todayMinutesBySubject(context: context)
        if today.isEmpty {
            return ("No active focus. No focus logged today.", "Checked focus status")
        }
        let lines = today.map { "- \($0.subject): \($0.minutes) min" }
        return ("No active focus.\nToday:\n" + lines.joined(separator: "\n"), "Checked focus status")
    }
}