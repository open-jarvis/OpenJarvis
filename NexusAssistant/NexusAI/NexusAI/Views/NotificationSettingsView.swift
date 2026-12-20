import SwiftUI
import SwiftData

struct NotificationSettingsView: View {
    @Environment(AppSettings.self) private var settings
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext

    @State private var refreshToken = 0

    var body: some View {
        @Bindable var settings = settings

        Form {
            Section {
                Toggle("Maintenance nudges", isOn: $settings.careRemindersEnabled)
                Stepper(value: $settings.careNudgeIntervalMin, in: 90...360, step: 30) {
                    HStack {
                        Text("About every")
                        Spacer()
                        Text(formatCareInterval(settings.careNudgeIntervalMin))
                            .foregroundStyle(palette.subtext0)
                            .monospacedDigit()
                    }
                }
                Toggle("Play a sound", isOn: $settings.careNudgeSound)
                HStack {
                    Text("Next nudge")
                    Spacer()
                    Text(nextNudgeLabel)
                        .foregroundStyle(palette.subtext0)
                }
            } header: {
                Text("Self-care nudge").foregroundStyle(palette.overlay2)
            } footer: {
                Text("Water, food, bathroom and breaks are combined into one gentle check-in. Logging any of them pushes the next one back.")
                    .foregroundStyle(palette.overlay1)
            }
            .listRowBackground(palette.mantle)

            Section {
                Stepper(value: $settings.waterIntervalMin, in: 15...240, step: 5) {
                    intervalRow("Water", minutes: settings.waterIntervalMin)
                }
                Stepper(value: $settings.foodIntervalMin, in: 60...480, step: 15) {
                    intervalRow("Food", minutes: settings.foodIntervalMin)
                }
                Stepper(value: $settings.bathroomIntervalMin, in: 30...300, step: 15) {
                    intervalRow("Bathroom", minutes: settings.bathroomIntervalMin)
                }
                Stepper(value: $settings.breakIntervalMin, in: 15...180, step: 5) {
                    intervalRow("Break", minutes: settings.breakIntervalMin)
                }
            } header: {
                Text("When each counts as due").foregroundStyle(palette.overlay2)
            } footer: {
                Text("Only items past these times are listed in the next nudge.")
                    .foregroundStyle(palette.overlay1)
            }
            .listRowBackground(palette.mantle)

            Section {
                Stepper(value: $settings.dailyNotificationLimit, in: 2...15) {
                    HStack {
                        Text("Daily limit")
                        Spacer()
                        Text("\(settings.dailyNotificationLimit)")
                            .foregroundStyle(palette.subtext0)
                            .monospacedDigit()
                    }
                }
                Stepper(value: $settings.minNotificationGapMin, in: 15...120, step: 15) {
                    intervalRow("Minimum spacing", minutes: settings.minNotificationGapMin)
                }
            } header: {
                Text("Overall limits").foregroundStyle(palette.overlay2)
            } footer: {
                Text("Task reminders you set always arrive. Everything else waits for a gap or is skipped once the daily limit is reached.")
                    .foregroundStyle(palette.overlay1)
            }
            .listRowBackground(palette.mantle)

            Section {
                quietPicker(label: "Quiet from", hhmm: $settings.quietStart)
                quietPicker(label: "Quiet until", hhmm: $settings.quietEnd)
            } header: {
                Text("Quiet hours").foregroundStyle(palette.overlay2)
            } footer: {
                Text("Nothing buzzes during quiet hours. Task reminders still land silently in Notification Center.")
                    .foregroundStyle(palette.overlay1)
            }
            .listRowBackground(palette.mantle)

            Section {
                Toggle("Alert when a focus block ends", isOn: $settings.focusEndAlert)
                Toggle("One follow-up if I keep going", isOn: $settings.focusFollowUp)
            } header: {
                Text("Focus").foregroundStyle(palette.overlay2)
            } footer: {
                Text("No halfway or progress pings.")
                    .foregroundStyle(palette.overlay1)
            }
            .listRowBackground(palette.mantle)

            Section {
                Toggle("Time chimes", isOn: $settings.timeChimesEnabled)
                Stepper(value: $settings.timeChimeIntervalMin, in: 10...120, step: 5) {
                    intervalRow("Chime every", minutes: settings.timeChimeIntervalMin)
                }
            } header: {
                Text("Time chimes").foregroundStyle(palette.overlay2)
            }
            .listRowBackground(palette.mantle)
        }
        .scrollContentBackground(.hidden)
        .background(palette.base)
        .foregroundStyle(palette.text)
        .navigationTitle("Notifications")
        .navigationBarTitleDisplayMode(.inline)
        .onChange(of: settings.careRemindersEnabled) { _, _ in reschedule() }
        .onChange(of: settings.careNudgeIntervalMin) { _, _ in reschedule() }
        .onChange(of: settings.careNudgeSound) { _, _ in reschedule() }
        .onChange(of: settings.waterIntervalMin) { _, _ in reschedule() }
        .onChange(of: settings.foodIntervalMin) { _, _ in reschedule() }
        .onChange(of: settings.bathroomIntervalMin) { _, _ in reschedule() }
        .onChange(of: settings.breakIntervalMin) { _, _ in reschedule() }
        .onChange(of: settings.dailyNotificationLimit) { _, _ in reschedule() }
        .onChange(of: settings.minNotificationGapMin) { _, _ in reschedule() }
        .onChange(of: settings.quietStart) { _, _ in reschedule() }
        .onChange(of: settings.quietEnd) { _, _ in reschedule() }
        .onChange(of: settings.focusEndAlert) { _, _ in reschedule() }
        .onChange(of: settings.focusFollowUp) { _, _ in reschedule() }
        .onChange(of: settings.timeChimesEnabled) { _, _ in reschedule() }
        .onChange(of: settings.timeChimeIntervalMin) { _, _ in reschedule() }
        .onAppear { refreshToken += 1 }
    }

    private var nextNudgeLabel: String {
        _ = refreshToken
        if let fire = NotificationGate.nextFire(kind: "care") {
            return fire.formatted(date: .omitted, time: .shortened)
        }
        return "None scheduled"
    }

    private func reschedule() {
        refreshToken += 1
        Task {
            await CareService.rescheduleAllReminders(context: modelContext)
            await TimeChimeService.refreshIfEnabled()
            await MainActor.run { refreshToken += 1 }
        }
    }

    private func intervalRow(_ label: String, minutes: Int) -> some View {
        HStack {
            Text(label)
            Spacer()
            Text("\(minutes) min")
                .foregroundStyle(palette.subtext0)
                .monospacedDigit()
        }
    }

    private func formatCareInterval(_ minutes: Int) -> String {
        let hours = minutes / 60
        let rem = minutes % 60
        if rem == 0 { return "\(hours) h" }
        return "\(hours) h \(rem) m"
    }

    private func quietPicker(label: String, hhmm: Binding<String>) -> some View {
        DatePicker(
            label,
            selection: quietDateBinding(hhmm: hhmm),
            displayedComponents: .hourAndMinute
        )
    }

    private func quietDateBinding(hhmm: Binding<String>) -> Binding<Date> {
        Binding(
            get: {
                dateFromHHMM(hhmm.wrappedValue) ?? Date()
            },
            set: { newValue in
                hhmm.wrappedValue = hhmmFromDate(newValue)
            }
        )
    }

    private func dateFromHHMM(_ hhmm: String) -> Date? {
        let parts = hhmm.split(separator: ":")
        guard parts.count == 2, let h = Int(parts[0]), let m = Int(parts[1]) else { return nil }
        var comps = Calendar.current.dateComponents([.year, .month, .day], from: Date())
        comps.hour = h
        comps.minute = m
        return Calendar.current.date(from: comps)
    }

    private func hhmmFromDate(_ date: Date) -> String {
        let comps = Calendar.current.dateComponents([.hour, .minute], from: date)
        let h = comps.hour ?? 0
        let m = comps.minute ?? 0
        return String(format: "%02d:%02d", h, m)
    }
}