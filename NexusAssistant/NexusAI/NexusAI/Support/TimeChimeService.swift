import Foundation
import SwiftData
import UserNotifications

/// Repeating time-awareness notifications during waking hours (rolling window under the 64 pending limit).
enum TimeChimeService {
    private static let windowCount = 24
    private static let idPrefix = "nexus-chime-"
    private static let chimeKind = "chime"

    @MainActor
    static func refreshIfEnabled(settings: AppSettings = .shared) async {
        let ids = (0..<windowCount).map { idPrefix + "\($0)" }
        NotificationGate.cancel(ids: ids)
        guard settings.timeChimesEnabled else { return }
        if QuietHours.isQuiet(quietStart: settings.quietStart, quietEnd: settings.quietEnd) {
            return
        }
        _ = await CareService.requestAuthorizationIfNeeded()
        let interval = max(5, settings.timeChimeIntervalMin)
        var next = nextAlignedChime(intervalMin: interval, settings: settings)
        for index in 0..<windowCount {
            let fire = next
            next = fire.addingTimeInterval(TimeInterval(interval * 60))
            if QuietHours.isQuiet(now: fire, quietStart: settings.quietStart, quietEnd: settings.quietEnd) {
                next = QuietHours.nextWakingDate(after: fire, quietStart: settings.quietStart, quietEnd: settings.quietEnd)
                continue
            }
            let body = chimeBody(at: fire)
            await scheduleChime(id: idPrefix + "\(index)", fire: fire, body: body)
        }
    }

    static func cancelAll() {
        let ids = (0..<windowCount).map { idPrefix + "\($0)" }
        NotificationGate.cancel(ids: ids)
    }

    private static func nextAlignedChime(intervalMin: Int, settings: AppSettings) -> Date {
        let now = Date()
        let cal = Calendar.current
        let minute = cal.component(.minute, from: now)
        let remainder = minute % intervalMin
        let add = remainder == 0 ? intervalMin : (intervalMin - remainder)
        var candidate = cal.date(byAdding: .minute, value: add, to: now) ?? now.addingTimeInterval(TimeInterval(intervalMin * 60))
        candidate = QuietHours.nextWakingDate(after: candidate, quietStart: settings.quietStart, quietEnd: settings.quietEnd)
        return candidate
    }

    private static func chimeBody(at date: Date) -> String {
        let time = date.formatted(date: .omitted, time: .shortened)
        return "It's \(time)."
    }

    private static func scheduleChime(id: String, fire: Date, body: String) async {
        let content = UNMutableNotificationContent()
        content.title = "Time check"
        content.body = body
        content.sound = .default
        content.userInfo = ["kind": SupportNotificationKind.chime]
        _ = await NotificationGate.schedule(
            id: id,
            kind: chimeKind,
            content: content,
            fire: fire,
            priority: .ambient
        )
    }
}