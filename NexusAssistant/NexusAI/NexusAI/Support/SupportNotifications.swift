import Foundation
import UserNotifications

enum SupportNotificationKind {
    static let care = "care"
    static let focus = "focus"
    static let chime = "chime"
    static let task = "task"
}

enum SupportNotificationIDs {
    static let careCategory = "nexus.care"
    static let focusCategory = "nexus.focus"

    static let careDone = "CARE_DONE"
    static let careSnooze = "CARE_SNOOZE"
    static let focusExtend = "FOCUS_EXTEND"
    static let focusStop = "FOCUS_STOP"
}

enum SupportNotificationSetup {
    static func registerCategories() async {
        let careDone = UNNotificationAction(
            identifier: SupportNotificationIDs.careDone,
            title: "Done",
            options: []
        )
        let careSnooze = UNNotificationAction(
            identifier: SupportNotificationIDs.careSnooze,
            title: "Later (1h)",
            options: []
        )
        let careCategory = UNNotificationCategory(
            identifier: SupportNotificationIDs.careCategory,
            actions: [careDone, careSnooze],
            intentIdentifiers: [],
            options: []
        )

        let extend = UNNotificationAction(
            identifier: SupportNotificationIDs.focusExtend,
            title: "Extend 15",
            options: []
        )
        let stop = UNNotificationAction(
            identifier: SupportNotificationIDs.focusStop,
            title: "Stop",
            options: []
        )
        let focusCategory = UNNotificationCategory(
            identifier: SupportNotificationIDs.focusCategory,
            actions: [extend, stop],
            intentIdentifiers: [],
            options: []
        )

        await MainActor.run {
            UNUserNotificationCenter.current().setNotificationCategories([careCategory, focusCategory])
        }
    }
}