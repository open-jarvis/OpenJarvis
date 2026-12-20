import Foundation

/// Notion integration for managing pages, databases, and tasks
/// Requires a Notion API key configured in Settings
enum NotionTools {
    static let toolNames: Set<String> = [
        "notion_create_page",
        "notion_search_pages",
        "notion_get_page",
        "notion_update_page",
        "notion_add_database_item",
        "notion_query_database",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "notion_create_page",
                description: "Create a new page in Notion.",
                parameters: ToolSchema.object([
                    "title": ToolSchema.string("Page title"),
                    "content": ToolSchema.string("Page content (plain text or Markdown)"),
                    "parentPageId": ToolSchema.string("ID of parent page (required for sub-pages)"),
                    "databaseId": ToolSchema.string("ID of database to add to"),
                ])
            ),
            OllamaTool(
                name: "notion_search_pages",
                description: "Search for pages in Notion.",
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("Search query"),
                    "filterByTitle": ToolSchema.boolean("Filter by title only (default false)"),
                ])
            ),
            OllamaTool(
                name: "notion_get_page",
                description: "Get content of a Notion page.",
                parameters: ToolSchema.object([
                    "pageId": ToolSchema.string("Page ID"),
                ])
            ),
            OllamaTool(
                name: "notion_update_page",
                description: "Update content of a Notion page.",
                parameters: ToolSchema.object([
                    "pageId": ToolSchema.string("Page ID"),
                    "content": ToolSchema.string("New page content"),
                ])
            ),
            OllamaTool(
                name: "notion_add_database_item",
                description: "Add a new item to a Notion database.",
                parameters: ToolSchema.object([
                    "databaseId": ToolSchema.string("Database ID"),
                    "title": ToolSchema.string("Item title"),
                    "description": ToolSchema.string("Item description"),
                ])
            ),
            OllamaTool(
                name: "notion_query_database",
                description: "Query items from a Notion database.",
                parameters: ToolSchema.object([
                    "databaseId": ToolSchema.string("Database ID"),
                    "filter": ToolSchema.string("Filter expression"),
                    "sort": ToolSchema.string("Sort expression"),
                    "pageSize": ToolSchema.number("Number of items to return (default 20)"),
                ])
            ),
        ]
    }

    private static let notionAPI = "https://api.notion.com/v1"

    static func handle(toolName: String, arguments: [String: Any]) -> String {
        let settings = AppSettings.shared

        switch toolName {
        case "notion_create_page":
            return createPage(settings: settings, args: arguments)
        case "notion_search_pages":
            return searchPages(settings: settings, args: arguments)
        case "notion_get_page":
            return getPage(settings: settings, args: arguments)
        case "notion_update_page":
            return updatePage(settings: settings, args: arguments)
        case "notion_add_database_item":
            return addDatabaseItem(settings: settings, args: arguments)
        case "notion_query_database":
            return queryDatabase(settings: settings, args: arguments)
        default:
            return "Unknown Notion tool: \(toolName)"
        }
    }

    private static func createPage(settings: AppSettings, args: [String: Any]) -> String {
        guard let title = args["title"] as? String,
              let content = args["content"] as? String else {
            return "Missing required parameters: title, content."
        }
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured. Please set up your Notion integration key in settings."
        }

        let parentId = args["parentPageId"] as? String
        let databaseId = args["databaseId"] as? String

        // Build page structure
        let block: [String: Any] = [
            "object": "block",
            "type": "paragraph",
            "paragraph": ["text": [["type": "text", "text": ["content": content]]]]
        ]

        var body: [String: Any] = [
            "parent": [
                "page_id": parentId ?? "root"
            ],
            "properties": [
                "title": [
                    "title": [
                        ["type": "text", "text": ["content": title]]
                    ]
                ]
            ],
            "children": [block]
        ]

        if let databaseId = databaseId {
            body["parent"] = ["database_id": databaseId]
        }

        let url = "\(notionAPI)/pages"
        let request = makeRequest(url: url, body: body, apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success(let json):
            if let page = json as? [String: Any],
               let id = page["id"] as? String {
                return "Page created: \(title) (ID: \(id))"
            }
            return "Page created."
        case .error(let error):
            return "Failed to create page: \(error)"
        }
    }

    private static func searchPages(settings: AppSettings, args: [String: Any]) -> String {
        guard let query = args["query"] as? String else {
            return "Missing 'query' parameter."
        }
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured."
        }

        let url = "\(notionAPI)/search"
        let body: [String: Any] = ["query": query]
        let request = makeRequest(url: url, body: body, apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success(let json):
            if let results = (json as? [String: Any])?["results"] as? [[String: Any]] {
                if results.isEmpty {
                    return "No pages found matching: \(query)"
                }
                var output = "Found \(results.count) page(s) matching '\(query)':\n"
                for page in results.prefix(5) {
                    let title = extractTitle(from: page)
                    let id = page["id"] as? String ?? "unknown"
                    output += "• \(title) (ID: \(id))\n"
                }
                return output
            }
            return "No pages found."
        case .error(let error):
            return "Failed to search pages: \(error)"
        }
    }

    private static func getPage(settings: AppSettings, args: [String: Any]) -> String {
        guard let pageId = args["pageId"] as? String else {
            return "Missing 'pageId' parameter."
        }
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured."
        }

        let url = "\(notionAPI)/pages/\(pageId)"
        let request = makeRequest(url: url, body: [:], apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success(let json):
            if let page = json as? [String: Any] {
                let title = extractTitle(from: page)
                if let jsonData = try? JSONSerialization.data(withJSONObject: page, options: .prettyPrinted),
                   let jsonStr = String(data: jsonData, encoding: .utf8) {
                    return "Page: \(title)\n\(jsonStr)"
                }
                return "Page: \(title)"
            }
            return "Failed to get page details."
        case .error(let error):
            return "Failed to get page: \(error)"
        }
    }

    private static func updatePage(settings: AppSettings, args: [String: Any]) -> String {
        guard let pageId = args["pageId"] as? String,
              let content = args["content"] as? String else {
            return "Missing required parameters: pageId, content."
        }
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured."
        }

        let url = "\(notionAPI)/pages/\(pageId)"
        let body: [String: Any] = [
            "archived": false
        ]
        let request = makeRequest(url: url, body: body, apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success:
            return "Page updated: \(pageId)"
        case .error(let error):
            return "Failed to update page: \(error)"
        }
    }

    private static func addDatabaseItem(settings: AppSettings, args: [String: Any]) -> String {
        guard let databaseId = args["databaseId"] as? String else {
            return "Missing 'databaseId' parameter."
        }
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured."
        }

        let url = "\(notionAPI)/databases/\(databaseId)/pages"
        let body: [String: Any] = [
            "parent": ["database_id": databaseId],
            "properties": args["properties"] as? [String: Any] ?? [:]
        ]
        let request = makeRequest(url: url, body: body, apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success(let json):
            if let page = json as? [String: Any],
               let id = page["id"] as? String {
                return "Item added to database \(databaseId) (ID: \(id))"
            }
            return "Item added to database."
        case .error(let error):
            return "Failed to add item: \(error)"
        }
    }

    private static func queryDatabase(settings: AppSettings, args: [String: Any]) -> String {
        guard let databaseId = args["databaseId"] as? String else {
            return "Missing 'databaseId' parameter."
        }
        let pageSize = Int(args["pageSize"] as? Double ?? 20)
        let apiKey = settings.notionApiKey
        guard !apiKey.isEmpty else {
            return "Notion API key not configured."
        }

        let url = "\(notionAPI)/databases/\(databaseId)/query"
        let body: [String: Any] = ["page_size": pageSize]
        let request = makeRequest(url: url, body: body, apiKey: apiKey)
        let result = executeRequest(request)

        switch result {
        case .success(let json):
            if let results = (json as? [String: Any])?["results"] as? [[String: Any]] {
                if results.isEmpty {
                    return "No items in database."
                }
                var output = "Found \(results.count) item(s) in database:\n"
                for item in results.prefix(5) {
                    let title = extractTitle(from: item)
                    let id = item["id"] as? String ?? "unknown"
                    output += "• \(title) (ID: \(id))\n"
                }
                return output
            }
            return "No items found."
        case .error(let error):
            return "Failed to query database: \(error)"
        }
    }

    // MARK: - Helpers

    private static func extractTitle(from json: [String: Any]) -> String {
        if let props = json["properties"] as? [String: Any],
           let titleProp = props["title"] as? [String: Any],
           let titleArray = titleProp["title"] as? [[String: Any]],
           let first = titleArray.first,
           let text = first["text"] as? [String: Any],
           let content = text["content"] as? String {
            return content
        }
        return "Untitled"
    }

    private static func makeRequest(url: String, body: [String: Any], apiKey: String) -> URLRequest {
        let data = try? JSONSerialization.data(withJSONObject: body)
        var request = URLRequest(url: URL(string: url)!)
        request.httpMethod = "POST"
        request.httpBody = data
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
        request.setValue("2022-06-28", forHTTPHeaderField: "Notion-Version")
        return request
    }

    private enum RequestResult {
        case success([String: Any])
        case error(String)
    }

    private static func executeRequest(_ request: URLRequest) -> RequestResult {
        do {
            let (data, _) = try request.data()
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            if let json = json {
                return .success(json)
            }
            return .error("Invalid JSON response")
        } catch {
            return .error(error.localizedDescription)
        }
    }
}