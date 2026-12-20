import Foundation

struct PendingCarePayload: Codable, Equatable {
    let type: String
    let at: Date
    let source: String
}

enum CareSyncQueue {
    private static let key = "pendingCareSyncQueue"

    static func enqueue(_ item: PendingCarePayload) {
        var items = load()
        items.append(item)
        save(items)
    }

    static func load() -> [PendingCarePayload] {
        guard let data = UserDefaults.standard.data(forKey: key),
              let items = try? JSONDecoder().decode([PendingCarePayload].self, from: data)
        else { return [] }
        return items
    }

    static func save(_ items: [PendingCarePayload]) {
        if let data = try? JSONEncoder().encode(items) {
            UserDefaults.standard.set(data, forKey: key)
        }
    }

    static func removeMatching(type: String, at: Date) {
        let items = load().filter { !($0.type == type && abs($0.at.timeIntervalSince(at)) < 2) }
        save(items)
    }
}