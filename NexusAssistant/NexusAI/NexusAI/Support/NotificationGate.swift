import Foundation
import UserNotifications

enum NotificationPriority: String, Codable {
    case needsYou, deferrable, ambient
}

struct GatePolicy {
    let dailyLimit: Int
    let minGapMinutes: Int
    let quietStart: String
    let quietEnd: String
    let calendar: Calendar

    static func from(_ settings: AppSettings, calendar: Calendar = .current) -> GatePolicy {
        GatePolicy(
            dailyLimit: settings.dailyNotificationLimit,
            minGapMinutes: settings.minNotificationGapMin,
            quietStart: settings.quietStart,
            quietEnd: settings.quietEnd,
            calendar: calendar
        )
    }
}

enum NotificationGate {
    struct Entry: Codable, Equatable {
        let id: String
        let kind: String
        let fire: Date
        let priority: NotificationPriority
    }

    private static let ledgerKey = "notificationLedger"
    private static let pruneAge: TimeInterval = 3 * 24 * 60 * 60

    // MARK: - Public API

    @discardableResult
    static func schedule(
        id: String,
        kind: String,
        content: UNMutableNotificationContent,
        fire: Date,
        priority: NotificationPriority
    ) async -> Date? {
        guard await TaskReminderScheduler.requestAuthorization() else { return nil }

        var entries = loadLedger()
        let now = Date()
        entries.removeAll { $0.id == id && $0.fire > now }

        let settings = AppSettings.shared
        let policy = GatePolicy.from(settings)

        guard let planned = plan(
            fire: fire,
            priority: priority,
            id: id,
            entries: entries,
            now: now,
            settings: policy
        ) else {
            saveLedger(entries)
            return nil
        }

        let deliverQuiet = QuietHours.isQuiet(
            now: planned,
            quietStart: policy.quietStart,
            quietEnd: policy.quietEnd,
            calendar: policy.calendar
        )

        content.threadIdentifier = kind
        switch priority {
        case .needsYou:
            if deliverQuiet {
                content.sound = nil
                content.interruptionLevel = .passive
            }
        case .deferrable:
            break
        case .ambient:
            break
        }

        let comps = policy.calendar.dateComponents(
            [.year, .month, .day, .hour, .minute],
            from: planned
        )
        let trigger = UNCalendarNotificationTrigger(dateMatching: comps, repeats: false)
        let request = UNNotificationRequest(identifier: id, content: content, trigger: trigger)
        try? await UNUserNotificationCenter.current().add(request)

        entries.append(Entry(id: id, kind: kind, fire: planned, priority: priority))
        entries = pruneOld(entries, now: now)
        saveLedger(entries)
        return planned
    }

    static func cancel(ids: [String]) {
        guard !ids.isEmpty else { return }
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: ids)
        // Past entries stay so spacing and the daily count remember what already fired.
        let now = Date()
        var entries = loadLedger()
        entries.removeAll { ids.contains($0.id) && $0.fire > now }
        saveLedger(entries)
    }

    static func lastFire(kind: String, before: Date = Date()) -> Date? {
        loadLedger()
            .filter { $0.kind == kind && $0.fire <= before }
            .map(\.fire)
            .max()
    }

    static func nextFire(kind: String) -> Date? {
        let now = Date()
        return loadLedger()
            .filter { $0.kind == kind && $0.fire > now }
            .map(\.fire)
            .min()
    }

    static func countForDay(containing date: Date, calendar: Calendar = .current) -> Int {
        let start = calendar.startOfDay(for: date)
        guard let end = calendar.date(byAdding: .day, value: 1, to: start) else { return 0 }
        return loadLedger().filter { entry in
            entry.fire >= start && entry.fire < end
                && (entry.priority == .needsYou || entry.priority == .deferrable)
        }.count
    }

    // MARK: - Planning

    static func plan(
        fire: Date,
        priority: NotificationPriority,
        id: String,
        entries: [Entry],
        now: Date,
        settings: GatePolicy
    ) -> Date? {
        switch priority {
        case .needsYou:
            return fire
        case .ambient:
            if QuietHours.isQuiet(
                now: fire,
                quietStart: settings.quietStart,
                quietEnd: settings.quietEnd,
                calendar: settings.calendar
            ) {
                return nil
            }
            let halfGap = TimeInterval(settings.minGapMinutes * 60 / 2)
            for entry in entries where entry.priority != .ambient && entry.id != id {
                if abs(entry.fire.timeIntervalSince(fire)) < halfGap {
                    return nil
                }
            }
            return fire
        case .deferrable:
            var candidate = fire
            for _ in 0..<20 {
                if countForDay(containing: candidate, calendar: settings.calendar, entries: entries)
                    >= settings.dailyLimit
                {
                    return nil
                }
                if QuietHours.isQuiet(
                    now: candidate,
                    quietStart: settings.quietStart,
                    quietEnd: settings.quietEnd,
                    calendar: settings.calendar
                ) {
                    candidate = QuietHours.nextWakingDate(
                        after: candidate,
                        quietStart: settings.quietStart,
                        quietEnd: settings.quietEnd,
                        calendar: settings.calendar
                    )
                    continue
                }
                var pushed = false
                var latestPush = candidate
                for entry in entries where entry.priority != .ambient && entry.id != id {
                    let gapSec = TimeInterval(settings.minGapMinutes * 60)
                    let diff = candidate.timeIntervalSince(entry.fire)
                    if abs(diff) < gapSec {
                        let push = entry.fire.addingTimeInterval(gapSec)
                        if push > latestPush { latestPush = push }
                        pushed = true
                    }
                }
                if pushed {
                    candidate = latestPush
                    continue
                }
                return candidate
            }
            return nil
        }
    }

    private static func countForDay(
        containing date: Date,
        calendar: Calendar,
        entries: [Entry]
    ) -> Int {
        let start = calendar.startOfDay(for: date)
        guard let end = calendar.date(byAdding: .day, value: 1, to: start) else { return 0 }
        return entries.filter { entry in
            entry.fire >= start && entry.fire < end
                && (entry.priority == .needsYou || entry.priority == .deferrable)
        }.count
    }

    // MARK: - Ledger persistence

    private static func loadLedger() -> [Entry] {
        guard let data = UserDefaults.standard.data(forKey: ledgerKey),
              let decoded = try? JSONDecoder().decode([Entry].self, from: data)
        else { return [] }
        return decoded
    }

    private static func saveLedger(_ entries: [Entry]) {
        let pruned = pruneOld(entries, now: Date())
        if let data = try? JSONEncoder().encode(pruned) {
            UserDefaults.standard.set(data, forKey: ledgerKey)
        }
    }

    private static func pruneOld(_ entries: [Entry], now: Date) -> [Entry] {
        let cutoff = now.addingTimeInterval(-pruneAge)
        return entries.filter { $0.fire >= cutoff }
    }
}