import SwiftUI
import SwiftData
import UserNotifications

@main
struct NexusApp: App {
    @State private var settings = AppSettings.shared

    init() {
        UNUserNotificationCenter.current().delegate = ReminderNotificationDelegate.shared
        Task {
            await SupportNotificationSetup.registerCategories()
            let ctx = AppModelContainer.shared.mainContext
            await CareService.rescheduleAllReminders(context: ctx)
            await TimeChimeService.refreshIfEnabled()
            await CareService.flushSyncQueue()
        }
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(settings)
                .environment(\.palette, settings.flavor.palette)
                .tint(settings.flavor.palette.accent)
                .preferredColorScheme(.dark)
                .onOpenURL { AppRouter.shared.handle(url: $0) }
        }
        .modelContainer(AppModelContainer.shared)
    }
}
