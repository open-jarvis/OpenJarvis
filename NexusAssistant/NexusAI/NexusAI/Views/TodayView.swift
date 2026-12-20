import AVFoundation
import SwiftData
import SwiftUI
import UIKit

struct TodayView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(AppSettings.self) private var settings
    @Environment(\.modelContext) private var modelContext
    @Environment(\.scenePhase) private var scenePhase

    @State private var now = Date()
    @State private var showStartFocus = false
    @State private var summary: DashboardSummary?
    @State private var summaryError: String?
    @State private var loadingSummary = false
    @State private var briefPlayer: AVPlayer?
    @State private var ticking: Task<Void, Never>?

    private var activeFocus: FocusSession? {
        FocusService.activeSession(context: modelContext)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 20) {
                    clockSection
                    dayProgressSection
                    focusSection
                    careGrid
                    todayFocusSection
                    dashboardSection
                }
                .padding()
            }
            .background(palette.base)
            .navigationTitle("Today")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .sheet(isPresented: $showStartFocus) {
                StartFocusSheet()
            }
            .onAppear {
                startClock()
                Task { await refreshDashboard() }
            }
            .onDisappear { ticking?.cancel() }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active {
                    now = Date()
                    Task {
                        await TimeChimeService.refreshIfEnabled()
                        await CareService.rescheduleAllReminders(context: modelContext)
                        await refreshDashboard()
                    }
                }
            }
        }
    }

    // MARK: - Clock

    private var clockSection: some View {
        VStack(spacing: 4) {
            Text(now, format: .dateTime.hour().minute())
                .font(.system(size: 56, weight: .medium, design: .rounded))
                .monospacedDigit()
                .foregroundStyle(palette.text)
            Text(now, format: .dateTime.weekday(.wide).month(.wide).day())
                .font(.subheadline)
                .foregroundStyle(palette.subtext0)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 8)
    }

  private var dayProgressSection: some View {
        let cal = Calendar.current
        let start = cal.startOfDay(for: now)
        let end = cal.date(byAdding: .day, value: 1, to: start) ?? now
        let total = end.timeIntervalSince(start)
        let elapsed = now.timeIntervalSince(start)
        let fraction = min(1, max(0, elapsed / total))
        let remaining = max(0, end.timeIntervalSince(now))
        let remH = Int(remaining) / 3600
        let remM = (Int(remaining) % 3600) / 60

        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Time left today")
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(palette.subtext1)
                Spacer()
                Text("\(remH)h \(remM)m")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(palette.subtext0)
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(palette.surface0)
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(palette.mauve)
                        .frame(width: geo.size.width * fraction)
                }
            }
            .frame(height: 10)
        }
        .padding()
        .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    // MARK: - Focus

    private var focusSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Focus")
                    .font(.headline)
                    .foregroundStyle(palette.text)
                Spacer()
                Button("Start") { showStartFocus = true }
                    .buttonStyle(.borderedProminent)
                    .tint(palette.mauve)
            }
            if let session = activeFocus {
                FocusRingCard(session: session, now: now, palette: palette) {
                    Task { await FocusService.stop(context: modelContext) }
                }
            } else {
                Text("No active session. A time budget can help you switch before hyperfocus carries you away.")
                    .font(.footnote)
                    .foregroundStyle(palette.subtext0)
            }
        }
        .padding()
        .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private var todayFocusSection: some View {
        let rows = FocusService.todayMinutesBySubject(context: modelContext)
        return Group {
            if !rows.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Focus today")
                        .font(.headline)
                        .foregroundStyle(palette.text)
                    ForEach(rows, id: \.subject) { row in
                        HStack {
                            Text(row.subject)
                                .foregroundStyle(palette.text)
                            Spacer()
                            Text("\(row.minutes) min")
                                .monospacedDigit()
                                .foregroundStyle(palette.subtext0)
                        }
                        .font(.subheadline)
                    }
                }
                .padding()
                .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            }
        }
    }

    // MARK: - Care

    private var careGrid: some View {
        let settings = settings
        let lastMap = CareService.lastPerType(context: modelContext)
        return VStack(alignment: .leading, spacing: 12) {
            Text("Care")
                .font(.headline)
                .foregroundStyle(palette.text)
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                ForEach(CareType.allCases) { type in
                    careGridButton(type: type, lastMap: lastMap, settings: settings)
                }
            }
        }
        .padding()
        .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func careGridButton(type: CareType, lastMap: [CareType: Date], settings: AppSettings) -> some View {
        let last = lastMap[type]
        let minutesSince = last.map { Int(now.timeIntervalSince($0) / 60) }
        let color: Color
        if let interval = type.intervalMinutes(settings: settings) {
            color = CareService.statusColor(minutesSince: minutesSince, interval: interval, palette: palette).color
        } else {
            color = palette.overlay1
        }
        return CareButton(
            type: type,
            age: CareService.relativeAge(since: last, now: now),
            color: color
        ) {
            CareService.log(type: type, context: modelContext)
            if settings.hapticsEnabled { UIImpactFeedbackGenerator(style: .light).impactOccurred() }
        }
    }

    // MARK: - Dashboard

    private var dashboardSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Dashboard")
                    .font(.headline)
                    .foregroundStyle(palette.text)
                Spacer()
                if loadingSummary { ProgressView().scaleEffect(0.8) }
            }
            if let summary {
                dashboardContent(summary)
            } else if let summaryError {
                Text(summaryError)
                    .font(.footnote)
                    .foregroundStyle(palette.subtext0)
            }
            HStack {
                Button("Open full dashboard") { openDashboard() }
                    .buttonStyle(.bordered)
                Button("Brief me") { playBrief() }
                    .buttonStyle(.borderedProminent)
                    .tint(palette.teal)
            }
            .font(.subheadline)
        }
        .padding()
        .background(palette.mantle, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    @ViewBuilder
    private func dashboardContent(_ summary: DashboardSummary) -> some View {
        if let greeting = summary.greeting, !greeting.isEmpty {
            Text(greeting)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(palette.text)
        }
        if let weather = summary.weather, let temp = weather.tempF, let place = weather.place {
            Label("\(Int(temp))°F in \(place)", systemImage: "cloud.sun.fill")
                .font(.footnote)
                .foregroundStyle(palette.subtext0)
            if let s = weather.summary { Text(s).font(.caption).foregroundStyle(palette.overlay1) }
        }
        if let events = summary.calendar, let first = events.first, let title = first.title {
            Label(title, systemImage: "calendar")
                .font(.footnote)
                .foregroundStyle(palette.subtext0)
        }
        if let unread = summary.email?.unread {
            Label("\(unread) unread emails", systemImage: "envelope")
                .font(.footnote)
                .foregroundStyle(palette.subtext0)
        }
        if let services = summary.services {
            let up = services.filter { $0.status == "up" }.count
            let down = services.filter { $0.status == "down" }.count
            Text("Services: \(up) up, \(down) down")
                .font(.footnote)
                .foregroundStyle(palette.subtext0)
        }
        if let models = summary.ai?.modelsLoaded, !models.isEmpty {
            let names = models.compactMap(\.name).joined(separator: ", ")
            Text("Models: \(names)")
                .font(.caption)
                .foregroundStyle(palette.overlay1)
                .lineLimit(2)
        }
        if let alerts = summary.alerts, !alerts.isEmpty {
            ForEach(alerts.prefix(3)) { alert in
                Text(alert.message ?? "")
                    .font(.caption)
                    .foregroundStyle(alert.level == "error" ? palette.red : palette.peach)
            }
        }
    }

    // MARK: - Actions

    private func startClock() {
        ticking?.cancel()
        ticking = Task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(30))
                await MainActor.run { now = Date() }
            }
        }
    }

    private func refreshDashboard() async {
        guard let base = settings.dashboardBaseURL else {
            summaryError = "Add a dashboard URL in Settings → Support, and connect Tailscale on this device."
            summary = nil
            return
        }
        loadingSummary = true
        defer { loadingSummary = false }
        do {
            summary = try await DashboardClient.fetchSummary(baseURL: base)
            summaryError = nil
        } catch {
            summary = nil
            summaryError = "Could not reach the dashboard. Open Tailscale and try again."
        }
    }

    private func openDashboard() {
        guard let url = settings.dashboardBaseURL else { return }
        UIApplication.shared.open(url)
    }

    private func playBrief() {
        guard let base = settings.dashboardBaseURL else { return }
        let url = DashboardClient.briefURL(baseURL: base)
        briefPlayer = AVPlayer(url: url)
        briefPlayer?.play()
    }
}

// MARK: - Focus ring

private struct FocusRingCard: View {
    let session: FocusSession
    let now: Date
    let palette: Palette
    let onStop: () -> Void

    private var progress: Double {
        let budget = max(1, session.budgetMinutes)
        let elapsed = Double(session.elapsedMinutes)
        return elapsed / Double(budget)
    }

    private var ringColor: Color {
        if progress >= 1.0 { return progress >= 1.3 ? palette.red : palette.peach }
        return palette.mauve
    }

    var body: some View {
        HStack(spacing: 16) {
            ZStack {
                Circle()
                    .stroke(palette.surface0, lineWidth: 8)
                Circle()
                    .trim(from: 0, to: min(1, progress))
                    .stroke(ringColor, style: StrokeStyle(lineWidth: 8, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                if progress > 1 {
                    Circle()
                        .trim(from: 0, to: min(1, progress - 1))
                        .stroke(palette.red.opacity(0.7), style: StrokeStyle(lineWidth: 4, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                        .padding(6)
                }
                VStack(spacing: 0) {
                    Text("\(session.elapsedMinutes)")
                        .font(.title3.weight(.semibold).monospacedDigit())
                    Text("/ \(session.budgetMinutes)m")
                        .font(.caption2)
                        .foregroundStyle(palette.overlay1)
                }
            }
            .frame(width: 88, height: 88)

            VStack(alignment: .leading, spacing: 6) {
                Text(session.subject)
                    .font(.headline)
                    .foregroundStyle(palette.text)
                    .lineLimit(2)
                Text(progress >= 1 ? "Past your planned time. Stopping is always okay." : "Gentle check-ins along the way.")
                    .font(.caption)
                    .foregroundStyle(palette.subtext0)
                Button("Stop focus", role: .destructive, action: onStop)
                    .font(.caption)
            }
            Spacer(minLength: 0)
        }
    }
}

private struct CareButton: View {
    let type: CareType
    let age: String
    let color: Color
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 8) {
                Image(systemName: type.systemImage)
                    .font(.title2)
                Text(type.label)
                    .font(.subheadline.weight(.semibold))
                Text(age)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(color)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 16)
            .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Start focus sheet

struct StartFocusSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext

    @State private var subject = ""
    @State private var customMinutes = 50

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Subject", text: $subject)
                        .textInputAutocapitalization(.sentences)
                }
                Section("Quick presets") {
                    presetButton(25)
                    presetButton(50)
                    presetButton(90)
                }
                Section("Custom") {
                    Stepper(value: $customMinutes, in: 5...240, step: 5) {
                        Text("\(customMinutes) minutes")
                            .monospacedDigit()
                    }
                    Button("Start \(customMinutes) min") { start(customMinutes) }
                        .disabled(subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .navigationTitle("Start focus")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
            }
        }
    }

    private func presetButton(_ minutes: Int) -> some View {
        Button("Start \(minutes) min") { start(minutes) }
            .disabled(subject.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    private func start(_ minutes: Int) {
        Task {
            _ = await FocusService.start(subject: subject, budgetMinutes: minutes, context: modelContext)
            await TimeChimeService.refreshIfEnabled()
            dismiss()
        }
    }
}