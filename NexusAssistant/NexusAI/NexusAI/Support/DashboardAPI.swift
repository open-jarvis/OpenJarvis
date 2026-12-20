import Foundation

struct DashboardSummary: Decodable, Sendable {
    let generatedAt: String?
    let greeting: String?
    let weather: WeatherBlock?
    let calendar: [CalendarEntry]?
    let email: EmailBlock?
    let tasks: [DashboardTask]?
    let finances: FinancesBlock?
    let services: [ServiceStatus]?
    let ai: AIBlock?
    let care: CareBlock?
    let focus: FocusBlock?
    let alerts: [DashboardAlert]?

    enum CodingKeys: String, CodingKey {
        case generatedAt = "generated_at"
        case greeting, weather, calendar, email, tasks, finances, services, ai, care, focus, alerts
    }

    struct WeatherBlock: Decodable, Sendable {
        let place: String?
        let tempF: Double?
        let feelsF: Double?
        let summary: String?
        let highF: Double?
        let lowF: Double?
        let precipPct: Double?

        enum CodingKeys: String, CodingKey {
            case place
            case tempF = "temp_f"
            case feelsF = "feels_f"
            case summary
            case highF = "high_f"
            case lowF = "low_f"
            case precipPct = "precip_pct"
        }
    }

    struct CalendarEntry: Decodable, Sendable, Identifiable {
        var id: String { (title ?? "") + (start ?? "") }
        let title: String?
        let start: String?
        let end: String?
        let location: String?
    }

    struct EmailBlock: Decodable, Sendable {
        let unread: Int?
        let top: [EmailTop]?

        struct EmailTop: Decodable, Sendable, Identifiable {
            var id: String { (from ?? "") + (subject ?? "") }
            let from: String?
            let subject: String?
        }
    }

    struct DashboardTask: Decodable, Sendable, Identifiable {
        var id: String { (title ?? "") + (due ?? "") }
        let title: String?
        let due: String?
    }

    struct FinancesBlock: Decodable, Sendable {
        let total: Double?
        let currency: String?
        let accounts: [Account]?

        struct Account: Decodable, Sendable, Identifiable {
            var id: String { (name ?? "") + (org ?? "") }
            let name: String?
            let org: String?
            let balance: Double?
        }
    }

    struct ServiceStatus: Decodable, Sendable, Identifiable {
        var id: String { (name ?? "") + (group ?? "") }
        let name: String?
        let group: String?
        let status: String?
        let detail: String?
    }

    struct AIBlock: Decodable, Sendable {
        let ollamaUp: Bool?
        let modelsLoaded: [LoadedModel]?
        let kokoroUp: Bool?
        let searxngUp: Bool?

        enum CodingKeys: String, CodingKey {
            case ollamaUp = "ollama_up"
            case modelsLoaded = "models_loaded"
            case kokoroUp = "kokoro_up"
            case searxngUp = "searxng_up"
        }

        struct LoadedModel: Decodable, Sendable, Identifiable {
            var id: String { name ?? UUID().uuidString }
            let name: String?
            let vramGb: Double?

            enum CodingKeys: String, CodingKey {
                case name
                case vramGb = "vram_gb"
            }
        }
    }

    struct CareBlock: Decodable, Sendable {
        let last: [String: String?]?
        let due: [CareDue]?

        struct CareDue: Decodable, Sendable, Identifiable {
            var id: String { type ?? UUID().uuidString }
            let type: String?
            let minutesOverdue: Int?
            let message: String?

            enum CodingKeys: String, CodingKey {
                case type
                case minutesOverdue = "minutes_overdue"
                case message
            }
        }
    }

    struct FocusBlock: Decodable, Sendable {
        let active: ActiveFocus?
        let today: [FocusToday]?

        struct ActiveFocus: Decodable, Sendable {
            let subject: String?
            let startedAt: String?
            let budgetMin: Int?
            let elapsedMin: Int?

            enum CodingKeys: String, CodingKey {
                case subject
                case startedAt = "started_at"
                case budgetMin = "budget_min"
                case elapsedMin = "elapsed_min"
            }
        }

        struct FocusToday: Decodable, Sendable, Identifiable {
            var id: String { subject ?? UUID().uuidString }
            let subject: String?
            let minutes: Int?
        }
    }

    struct DashboardAlert: Decodable, Sendable, Identifiable {
        var id: String { message ?? UUID().uuidString }
        let level: String?
        let message: String?
    }
}

enum DashboardClient {
    static func fetchSummary(baseURL: URL) async throws -> DashboardSummary {
        let url = baseURL.appendingPathComponent("api/summary")
        var request = URLRequest(url: url)
        request.timeoutInterval = 12
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        let decoder = JSONDecoder()
        return try decoder.decode(DashboardSummary.self, from: data)
    }

    static func briefURL(baseURL: URL) -> URL {
        baseURL.appendingPathComponent("api/brief.mp3")
    }

    static func isoUTC(_ date: Date) -> String {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        f.timeZone = TimeZone(secondsFromGMT: 0)
        return f.string(from: date)
    }
}