import Foundation

/// Wall-clock timer for measuring operation durations in human-readable format.
/// Use `Measure.timer()` to get a new timer, then `elapsedFormatted` or `elapsedMillis` to read it.
public struct Timer {
    private let start: Date

    public init() {
        self.start = Date()
    }

    /// Elapsed time as a human-readable string.
    /// Under 1 hour: mm:ss (e.g. "3:45"), over 1 hour: hh:mm:ss (e.g. "1:02:15").
    public var elapsedFormatted: String {
        let secs = floor(elapsed())
        let hours = secs / 3600
        let mins = (secs - hours * 3600) / 60
        let seconds = secs - hours * 3600 - mins * 60
        if hours > 0 {
            return String(format: "%d:%02d:%02d", Int(hours), Int(mins), Int(seconds))
        }
        return String(format: "%d:%02d", Int(mins), Int(seconds))
    }

    /// Elapsed time in milliseconds as an integer.
    public var elapsedMillis: Int {
        Int(elapsed() * 1000)
    }

    /// Elapsed time in seconds as a TimeInterval.
    public func elapsed() -> TimeInterval {
        Date().timeIntervalSince(start)
    }
}
