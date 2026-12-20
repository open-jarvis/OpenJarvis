import SwiftUI
import SwiftData

struct SupportSettingsSection: View {
    @Environment(AppSettings.self) private var settings
    @Environment(\.palette) private var palette

    var body: some View {
        @Bindable var settings = settings

        Section {
            NavigationLink {
                NotificationSettingsView()
            } label: {
                Label("Notifications", systemImage: "bell.badge")
            }
            Toggle("Sync care to dashboard", isOn: $settings.syncCareToDashboard)
        } header: {
            Text("Care").foregroundStyle(palette.overlay2)
        } footer: {
            Text("Tune nudges, quiet hours, focus alerts, and time chimes.")
                .foregroundStyle(palette.overlay1)
        }

        Section {
            TextField("https://netcup-gateway.taild5c0d3.ts.net", text: $settings.dashboardURL)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
        } header: {
            Text("Command center").foregroundStyle(palette.overlay2)
        } footer: {
            Text("Tailscale URL for your home dashboard summary and brief.")
                .foregroundStyle(palette.overlay1)
        }
    }
}