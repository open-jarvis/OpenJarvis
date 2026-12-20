import Foundation
import SwiftData
import SwiftUI
import UserNotifications

struct CareDueItem: Sendable {
    let type: CareType
    let minutesOverdue: Int
    let message: String
}

enum CareService {
    static let nudgeID = "nexus-care-nudge"
    private static let nudgeKind = "care"

    private static var legacyReminderIDs: [String] {
        CareType.allCases.flatMap { type in
            ["nexus-care-\(type.rawValue)", "nexus-care-\(type.rawValue)-snooze"]
        }
    }

    // MARK: - Logging

    @MainActor
    static func log(
        type: CareType,
        at: Date = Date(),
        source: String = "nexus",
        context: ModelContext
    ) {
        let event = CareEvent(type: type, at: at, source: source)
        context.insert(event)
        try? context.save()

        if AppSettings.shared.syncCareToDashboard {
            Task { await postCare(type: type, at: at, source: source) }
        }
        Task { await rescheduleAllReminders(context: context) }
    }

    // MARK: - Status

    @MainActor
    static func lastEvent(for type: CareType, context: ModelContext) -> CareEvent? {
        let raw = type.rawValue
        var descriptor = FetchDescriptor<CareEvent>(
            predicate: #Predicate { $0.typeRaw == raw },
            sortBy: [SortDescriptor(\.at, order: .reverse)]
        )
        descriptor.fetchLimit = 1
        return try? context.fetch(descriptor).first
    }

    @MainActor
    static func lastPerType(context: ModelContext) -> [CareType: Date] {
        var result: [CareType: Date] = [:]
        for type in CareType.allCases {
            if let at = lastEvent(for: type, context: context)?.at {
                result[type] = at
            }
        }
        return result
    }

    @MainActor
    static func dueItems(settings: AppSettings = .shared, context: ModelContext, now: Date = Date()) -> [CareDueItem] {
        guard settings.careRemindersEnabled else { return [] }
        if QuietHours.isQuiet(now: now, quietStart: settings.quietStart, quietEnd: settings.quietEnd) {
            return []
        }
        var due: [CareDueItem] = []
        for type in CareType.allCases {
            guard let interval = type.intervalMinutes(settings: settings) else { continue }
            let last = lastEvent(for: type, context: context)?.at
            let elapsed: Int
            if let last {
                elapsed = Int(now.timeIntervalSince(last) / 60)
            } else {
                elapsed = interval + 1
            }
            if elapsed >= interval {
                let overdue = elapsed - interval
                let msg = gentleDueMessage(type: type, overdueMinutes: overdue)
                due.append(CareDueItem(type: type, minutesOverdue: overdue, message: msg))
            }
        }
        return due
    }

    static func gentleDueMessage(type: CareType, overdueMinutes: Int) -> String {
        let base: String
        switch type {
        case .water: base = "A sip of water might help."
        case .food: base = "Something to eat when you are ready."
        case .bathroom: base = "A quick bathroom break."
        case .break: base = "A short pause can reset your focus."
        case .meds: base = "Time for meds, if that applies today."
        }
        if overdueMinutes > 30 {
            return base + " No rush."
        }
        return base
    }

    static func relativeAge(since date: Date?, now: Date = Date()) -> String {
        guard let date else { return "Not yet" }
        let minutes = Int(now.timeIntervalSince(date) / 60)
        if minutes < 1 { return "Just now" }
        if minutes < 60 { return "\(minutes)m ago" }
        let hours = minutes / 60
        let rem = minutes % 60
        if rem == 0 { return "\(hours)h ago" }
        return "\(hours)h \(rem)m ago"
    }

    static func statusColor(minutesSince: Int?, interval: Int, palette: Palette) -> (color: Color, label: String) {
        guard let minutesSince else {
            return (palette.overlay1, "unknown")
        }
        let ratio = Double(minutesSince) / Double(max(interval, 1))
        if ratio < 0.6 { return (palette.green, "ok") }
        if ratio < 1.0 { return (palette.yellow, "soon") }
        if ratio < 1.5 { return (palette.peach, "due") }
        return (palette.red, "overdue")
    }

    // MARK: - Dashboard sync

    static func postCare(type: CareType, at: Date, source: String) async {
        guard let base = AppSettings.shared.dashboardBaseURL else {
            CareSyncQueue.enqueue(PendingCarePayload(type: type.rawValue, at: at, source: source))
            return
        }
        let url = base.appendingPathComponent("api/care")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        let body: [String: Any] = [
            "type": type.rawValue,
            "at": DashboardClient.isoUTC(at),
            "source": source,
        ]
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                throw URLError(.badServerResponse)
            }
            CareSyncQueue.removeMatching(type: type.rawValue, at: at)
        } catch {
            CareSyncQueue.enqueue(PendingCarePayload(type: type.rawValue, at: at, source: source))
        }
    }

    static func flushSyncQueue() async {
        let pending = CareSyncQueue.load()
        guard !pending.isEmpty else { return }
        for item in pending {
            guard let type = CareType.from(item.type) else { continue }
            await postCare(type: type, at: item.at, source: item.source)
        }
    }

    // MARK: - Notifications

    static func requestAuthorizationIfNeeded() async -> Bool {
        await TaskReminderScheduler.requestAuthorization()
    }

    @MainActor
    static func rescheduleAllReminders(context: ModelContext) async {
        NotificationGate.cancel(ids: legacyReminderIDs)

        guard AppSettings.shared.careRemindersEnabled else {
            NotificationGate.cancel(ids: [nudgeID])
            return
        }
        _ = await requestAuthorizationIfNeeded()

        let settings = AppSettings.shared
        let now = Date()

        let lastNudge = NotificationGate.lastFire(kind: nudgeKind)
        let spacingFloor: Date
        if let lastNudge {
            spacingFloor = lastNudge.addingTimeInterval(TimeInterval(settings.careNudgeIntervalMin * 60))
        } else {
            // First nudge ever: keep an already planned one so reopening the app does not keep pushing it.
            spacingFloor = NotificationGate.nextFire(kind: nudgeKind) ?? now.addingTimeInterval(20 * 60)
        }

        var earliestDue = now
        var anyDue = false
        for type in CareType.nudgeTypes {
            guard let interval = type.intervalMinutes(settings: settings) else { continue }
            let lastAt = lastEvent(for: type, context: context)?.at
            let dueAt: Date
            if let lastAt {
                dueAt = lastAt.addingTimeInterval(TimeInterval(interval * 60))
            } else {
                dueAt = now
            }
            if !anyDue || dueAt < earliestDue {
                earliestDue = dueAt
            }
            anyDue = true
        }

        guard anyDue else { return }

        let candidate = max(spacingFloor, earliestDue)

        var dueTypes: [CareType] = []
        for type in CareType.nudgeTypes {
            guard let interval = type.intervalMinutes(settings: settings) else { continue }
            let lastAt = lastEvent(for: type, context: context)?.at
            let dueAt: Date
            if let lastAt {
                dueAt = lastAt.addingTimeInterval(TimeInterval(interval * 60))
            } else {
                dueAt = now
            }
            if dueAt <= candidate {
                dueTypes.append(type)
            }
        }

        if dueTypes.isEmpty { return }

        let list = naturalList(dueTypes.map(\.maintenanceLabel))
        let content = UNMutableNotificationContent()
        content.title = "Maintenance check"
        content.body = nudgeBody(list: list, at: candidate)
        content.categoryIdentifier = SupportNotificationIDs.careCategory
        content.sound = settings.careNudgeSound ? .default : nil
        content.interruptionLevel = .active
        content.userInfo = [
            "kind": SupportNotificationKind.care,
            "careTypes": dueTypes.map(\.rawValue),
        ]

        NotificationGate.cancel(ids: [nudgeID])
        _ = await NotificationGate.schedule(
            id: nudgeID,
            kind: nudgeKind,
            content: content,
            fire: candidate,
            priority: .deferrable
        )
    }

    static func cancelAllReminders() {
        NotificationGate.cancel(ids: [nudgeID] + legacyReminderIDs)
    }

    static func snoozeNudge(minutes: Int = 60) async {
        let settings = AppSettings.shared
        let content = UNMutableNotificationContent()
        content.title = "Maintenance check"
        content.body = "Quick systems check when you have a moment."
        content.categoryIdentifier = SupportNotificationIDs.careCategory
        content.sound = settings.careNudgeSound ? .default : nil
        content.interruptionLevel = .active
        content.userInfo = [
            "kind": SupportNotificationKind.care,
            "careTypes": CareType.nudgeTypes.map(\.rawValue),
        ]
        let fire = Date().addingTimeInterval(TimeInterval(minutes * 60))
        NotificationGate.cancel(ids: [nudgeID])
        _ = await NotificationGate.schedule(
            id: nudgeID,
            kind: nudgeKind,
            content: content,
            fire: fire,
            priority: .deferrable
        )
    }

    // MARK: - Copy helpers

    private static func naturalList(_ items: [String]) -> String {
        switch items.count {
        case 0: return ""
        case 1: return items[0]
        case 2: return "\(items[0]) and \(items[1])"
        default:
            let head = items.dropLast().joined(separator: ", ")
            return "\(head) and \(items.last!)"
        }
    }

    private static func nudgeBody(list: String, at: Date) -> String {
        let hour = Calendar.current.component(.hour, from: at)
        let templateIndex = hour % 3
        switch templateIndex {
        case 0:
            return "Routine maintenance window: \(list). Top up whatever is low at your next natural pause."
        case 1:
            return "Quick systems check: \(list). Handle what you need, skip what you don't."
        default:
            return "Scheduled upkeep: \(list). No rush, whenever you reach a good stopping point."
        }
    }
}