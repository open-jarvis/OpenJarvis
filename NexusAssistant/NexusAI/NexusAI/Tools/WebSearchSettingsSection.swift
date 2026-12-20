import SwiftUI

struct WebSearchSettingsSection: View {
    @Environment(AppSettings.self) private var settings
    @Environment(\.palette) private var palette

    @State private var testing = false
    @State private var testMessage: String?

    var body: some View {
        @Bindable var settings = settings

        return Section {
            TextField("SearXNG URL", text: $settings.searxngURL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .keyboardType(.URL)

            Button {
                Task { await runTestSearch() }
            } label: {
                HStack {
                    Label("Test search", systemImage: "magnifyingglass")
                    Spacer()
                    if testing { ProgressView() }
                }
            }
            .disabled(testing)

            if let testMessage {
                Text(testMessage)
                    .font(.footnote)
                    .foregroundStyle(testMessage.hasPrefix("Error") ? palette.red : palette.green)
            }
        } header: {
            Text("Web search")
                .foregroundStyle(palette.overlay2)
        } footer: {
            Text(
                """
                Nexus uses your SearXNG instance for web_search (GET /search?format=json — enable the JSON \
                format in SearXNG settings). Leave the URL empty or if the instance is unreachable, search falls \
                back to DuckDuckGo HTML scraping.
                """
            )
            .foregroundStyle(palette.overlay1)
        }
        .listRowBackground(palette.mantle)
    }

    private func runTestSearch() async {
        testing = true
        defer { testing = false }
        testMessage = nil

        let outcome = await WebTools.execute(
            name: "web_search",
            arguments: ["query": .string("weather")]
        )
        let result = outcome.result
        if result.hasPrefix("Error:") {
            testMessage = result
            return
        }
        let count = countSearchResults(in: result)
        if count == 0 {
            testMessage = "Search OK but no numbered results returned."
        } else {
            testMessage = "Search OK — \(count) result\(count == 1 ? "" : "s")."
        }
    }

    private func countSearchResults(in text: String) -> Int {
        guard let regex = try? NSRegularExpression(pattern: #"(?m)^\d+\.\s"#, options: []) else { return 0 }
        return regex.numberOfMatches(in: text, options: [], range: NSRange(text.startIndex..., in: text))
    }
}