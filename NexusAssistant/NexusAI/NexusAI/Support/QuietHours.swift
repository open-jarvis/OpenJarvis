import Foundation

enum QuietHours {
    /// `quietStart` / `quietEnd` are "HH:mm" in the user's local time zone. Overnight spans are supported.
    static func isQuiet(now: Date = Date(), quietStart: String, quietEnd: String, calendar: Calendar = .current) -> Bool {
        guard let start = minutesSinceMidnight(quietStart), let end = minutesSinceMidnight(quietEnd) else {
            return false
        }
        let comps = calendar.dateComponents([.hour, .minute], from: now)
        let nowMin = (comps.hour ?? 0) * 60 + (comps.minute ?? 0)
        if start <= end {
            return nowMin >= start && nowMin < end
        }
        return nowMin >= start || nowMin < end
    }

  static func nextWakingDate(
        after date: Date,
        quietStart: String,
        quietEnd: String,
        calendar: Calendar = .current
    ) -> Date {
        if !isQuiet(now: date, quietStart: quietStart, quietEnd: quietEnd, calendar: calendar) {
            return date
        }
        guard let endMin = minutesSinceMidnight(quietEnd) else { return date }
        var comps = calendar.dateComponents([.year, .month, .day], from: date)
        comps.hour = endMin / 60
        comps.minute = endMin % 60
        comps.second = 0
        guard var candidate = calendar.date(from: comps) else { return date }
        if candidate <= date {
            candidate = calendar.date(byAdding: .day, value: 1, to: candidate) ?? candidate
        }
        return candidate
    }

    private static func minutesSinceMidnight(_ hhmm: String) -> Int? {
        let parts = hhmm.split(separator: ":")
        guard parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]), (0..<24).contains(h), (0..<60).contains(m) else {
            return nil
        }
        return h * 60 + m
    }
}