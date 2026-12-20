import Foundation
import SwiftData
import UserNotifications

enum FocusService {
    // MARK: - Session CRUD

    @MainActor
    static func activeSession(context: ModelContext) -> FocusSession? {
        let descriptor = FetchDescriptor<FocusSession>(
            predicate: #Predicate { $0.endedAt == nil },
            sortBy: [SortDescriptor(\.startedAt, order: .reverse)]
        )
        return (try? context.fetch(descriptor))?.first
    }

    @MainActor
    static func start(subject: String, budgetMinutes: Int, context: ModelContext) async -> FocusSession? {
        let trimmed = subject.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, budgetMinutes > 0 else { return nil }
        if let active = activeSession(context: context) {
            await stop(session: active, context: context)
        }
        let session = FocusSession(subject: trimmed, budgetMinutes: budgetMinutes)
        context.insert(session)
        try? context.save()
        await scheduleMilestones(for: session)
        await postFocus(action: "start", session: session)
        return session
    }

    @MainActor
    static func stop(session: FocusSession? = nil, context: ModelContext) async {
        let target = session ?? activeSession(context: context)
        guard let target, target.endedAt == nil else { return }
        target.endedAt = Date()
        try? context.save()
        cancelMilestones(for: target)
        await postFocus(action: "stop", session: target)
        await TimeChimeService.refreshIfEnabled()
    }

    @MainActor
    static func extendActive(by minutes: Int = 15, context: ModelContext) async {
        guard let session = activeSession(context: context) else { return }
        session.budgetMinutes += minutes
        try? context.save()
        await scheduleMilestones(for: session)
    }

    @MainActor
    static func todayMinutesBySubject(context: ModelContext) -> [(subject: String, minutes: Int)] {
        let cal = Calendar.current
        let start = cal.startOfDay(for: Date())
        guard let end = cal.date(byAdding: .day, value: 1, to: start) else { return [] }
        let descriptor = FetchDescriptor<FocusSession>(
            predicate: #Predicate { $0.startedAt >= start && $0.startedAt < end }
        )
        let sessions = (try? context.fetch(descriptor)) ?? []
        var totals: [String: Int] = [:]
        for session in sessions {
            let endTime = session.endedAt ?? Date()
            let mins = max(0, Int(endTime.timeIntervalSince(session.startedAt) / 60))
            totals[session.subject, default: 0] += mins
        }
        return totals.map { ($0.key, $0.value) }.sorted { $0.minutes > $1.minutes }
    }

    // MARK: - Dashboard

    static func postFocus(action: String, session: FocusSession) async {
        guard let base = AppSettings.shared.dashboardBaseURL else { return }
        let url = base.appendingPathComponent("api/focus")
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = [
            "action": action,
            "source": "nexus",
        ]
        if action == "start" {
            body["subject"] = session.subject
            body["budget_min"] = session.budgetMinutes
        }
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        _ = try? await URLSession.shared.data(for: request)
    }

    // MARK: - Notifications

    private static func endID(for session: FocusSession) -> String {
        "nexus-focus-\(session.id.uuidString)-end"
    }

    private static func followID(for session: FocusSession) -> String {
        "nexus-focus-\(session.id.uuidString)-follow"
    }

    private static func legacyMilestoneIDs(for session: FocusSession) -> [String] {
        let base = session.id.uuidString
        return [
            "nexus-focus-\(base)-50",
            "nexus-focus-\(base)-90",
            "nexus-focus-\(base)-100",
        ]
    }

    private static func overrunPrefix(for session: FocusSession) -> String {
        "nexus-focus-\(session.id.uuidString)-over-"
    }

    static func cancelMilestones(for session: FocusSession) {
        var ids = legacyMilestoneIDs(for: session)
        ids.append(endID(for: session))
        ids.append(followID(for: session))
        ids.append(overrunPrefix(for: session) + "0")
        NotificationGate.cancel(ids: ids)
        UNUserNotificationCenter.current().getPendingNotificationRequests { requests in
            let prefix = overrunPrefix(for: session)
            let overrun = requests.map(\.identifier).filter { $0.hasPrefix(prefix) }
            if !overrun.isEmpty {
                NotificationGate.cancel(ids: overrun)
            }
        }
    }

    static func scheduleMilestones(for session: FocusSession) async {
        _ = await CareService.requestAuthorizationIfNeeded()
        cancelMilestones(for: session)

        let settings = AppSettings.shared
        let budget = TimeInterval(session.budgetMinutes * 60)
        let endFire = session.startedAt.addingTimeInterval(budget)

        if settings.focusEndAlert, endFire > Date() {
            let body = "Planned \(session.budgetMinutes) minutes on \(session.subject) are done. Wrap up or extend 15?"
            await scheduleFocusNotification(
                id: endID(for: session),
                session: session,
                fire: endFire,
                title: "Focus block complete",
                body: body,
                priority: .needsYou
            )
        }

        if settings.focusFollowUp {
            let followFire = endFire.addingTimeInterval(30 * 60)
            if followFire > Date() {
                let body = "Over the planned time on \(session.subject). Extend or stop whenever you're ready."
                await scheduleFocusNotification(
                    id: followID(for: session),
                    session: session,
                    fire: followFire,
                    title: "Focus block",
                    body: body,
                    priority: .deferrable
                )
            }
        }
    }

    private static func scheduleFocusNotification(
        id: String,
        session: FocusSession,
        fire: Date,
        title: String,
        body: String,
        priority: NotificationPriority
    ) async {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.categoryIdentifier = SupportNotificationIDs.focusCategory
        content.sound = .default
        content.userInfo = [
            "kind": SupportNotificationKind.focus,
            "sessionID": session.id.uuidString,
        ]
        _ = await NotificationGate.schedule(
            id: id,
            kind: SupportNotificationKind.focus,
            content: content,
            fire: fire,
            priority: priority
        )
    }

    static func wellbeingLine(session: FocusSession?) -> String? {
        guard let session else { return nil }
        let elapsed = session.elapsedMinutes
        return "Active focus: \"\(session.subject)\" for \(elapsed) of \(session.budgetMinutes) planned minutes."
    }
}