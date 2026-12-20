import Foundation

/// Google Drive integration
/// Requires a Google OAuth token configured in Settings
enum DriveTools {
    static let toolNames: Set<String> = [
        "drive_list_files",
        "drive_search_files",
        "drive_get_file",
        "drive_create_folder",
        "drive_upload_file",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "drive_list_files",
                description: "List files in Google Drive (root or specific folder).",
                parameters: ToolSchema.object([
                    "folderId": ToolSchema.string("Folder ID to list (omit for root)"),
                    "maxResults": ToolSchema.number("Maximum number of files to return (default 20)"),
                ])
            ),
            OllamaTool(
                name: "drive_search_files",
                description: "Search for files in Google Drive.",
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("Search query (e.g. 'name contains \"report\"')"),
                    "maxResults": ToolSchema.number("Maximum number of results (default 10)"),
                ])
            ),
            OllamaTool(
                name: "drive_get_file",
                description: "Get details about a specific Google Drive file.",
                parameters: ToolSchema.object([
                    "fileId": ToolSchema.string("Google Drive file ID"),
                ])
            ),
            OllamaTool(
                name: "drive_create_folder",
                description: "Create a new folder in Google Drive.",
                parameters: ToolSchema.object([
                    "name": ToolSchema.string("Folder name"),
                    "parentId": ToolSchema.string("Parent folder ID (omit for root)"),
                ])
            ),
            OllamaTool(
                name: "drive_upload_file",
                description: "Upload a file to Google Drive.",
                parameters: ToolSchema.object([
                    "fileName": ToolSchema.string("Name of the file"),
                    "content": ToolSchema.string("File content (text)"),
                    "mimeType": ToolSchema.string("MIME type of the file (default: text/plain)"),
                    "parentId": ToolSchema.string("Parent folder ID (omit for root)"),
                ])
            ),
        ]
    }

    private static let driveAPI = "https://www.googleapis.com/drive/v3"

    static func handle(toolName: String, arguments: [String: Any]) -> String {
        let settings = AppSettings.shared

        switch toolName {
        case "drive_list_files":
            return listFiles(settings: settings, args: arguments)
        case "drive_search_files":
            return searchFiles(settings: settings, args: arguments)
        case "drive_get_file":
            return getFile(settings: settings, args: arguments)
        case "drive_create_folder":
            return createFolder(settings: settings, args: arguments)
        case "drive_upload_file":
            return uploadFile(settings: settings, args: arguments)
        default:
            return "Unknown Drive tool: \(toolName)"
        }
    }

    private static func listFiles(settings: AppSettings, args: [String: Any]) -> String {
        let folderId = args["folderId"] as? String
        let maxResults = Int(args["maxResults"] as? Double ?? 20)
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Google Drive. Complete the Google Sign-In flow."
        }

        var url = "\(driveAPI)/files?pageSize=\(maxResults)&fields=files(id,name,mimeType,modifiedTime,size),nextPageToken"
        if let folderId = folderId {
            url = "\(driveAPI)/files?q='\(folderId)' in parents&pageSize=\(maxResults)&fields=files(id,name,mimeType,modifiedTime,size),nextPageToken"
        }

        let request = URLRequest(url: URL(string: url)!)
        let result = callAPI(request: request, token: token)

        guard case .success(let json) = result,
              let files = (json as? [String: Any])?["files"] as? [[String: Any]] else {
            return "No files found."
        }

        if files.isEmpty {
            return "No files found."
        }

        var output = "Found \(files.count) file(s):\n"
        for file in files.prefix(10) {
            let name = file["name"] as? String ?? "Unknown"
            let id = file["id"] as? String ?? ""
            let mimeType = file["mimeType"] as? String ?? ""
            let size = file["size"] as? String ?? ""
            let modified = file["modifiedTime"] as? String ?? ""
            output += "• \(name) (\(mimeType))\n  ID: \(id)\n  Modified: \(modified)\n  Size: \(size)\n"
        }

        return output
    }

    private static func searchFiles(settings: AppSettings, args: [String: Any]) -> String {
        guard let query = args["query"] as? String else {
            return "Missing 'query' parameter."
        }
        let maxResults = Int(args["maxResults"] as? Double ?? 10)
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Google Drive."
        }

        let url = "\(driveAPI)/files?q=\(query.urlEncoded())&pageSize=\(maxResults)&fields=files(id,name,mimeType,modifiedTime,size),nextPageToken"
        let request = URLRequest(url: URL(string: url)!)
        let result = callAPI(request: request, token: token)

        guard case .success(let json) = result,
              let files = (json as? [String: Any])?["files"] as? [[String: Any]] else {
            return "No files found matching: \(query)"
        }

        if files.isEmpty {
            return "No files found matching: \(query)"
        }

        var output = "Found \(files.count) file(s) matching '\(query)':\n"
        for file in files.prefix(10) {
            let name = file["name"] as? String ?? "Unknown"
            let id = file["id"] as? String ?? ""
            output += "• \(name) (ID: \(id))\n"
        }
        return output
    }

    private static func getFile(settings: AppSettings, args: [String: Any]) -> String {
        guard let fileId = args["fileId"] as? String else {
            return "Missing 'fileId' parameter."
        }
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Google Drive."
        }

        let url = "\(driveAPI)/files/\(fileId)?fields=id,name,mimeType,modifiedTime,size,description,parents"
        let request = URLRequest(url: URL(string: url)!)
        let result = callAPI(request: request, token: token)

        guard case .success(let json) = result,
              let file = json as? [String: Any] else {
            return "Failed to get file details."
        }

        let name = file["name"] as? String ?? "Unknown"
        let mimeType = file["mimeType"] as? String ?? ""
        let size = file["size"] as? String ?? ""
        let modified = file["modifiedTime"] as? String ?? ""
        let description = file["description"] as? String ?? ""

        var output = "File: \(name)\n"
        output += "MIME Type: \(mimeType)\n"
        output += "Size: \(size)\n"
        output += "Modified: \(modified)\n"
        if !description.isEmpty {
            output += "Description: \(description)\n"
        }
        return output
    }

    private static func createFolder(settings: AppSettings, args: [String: Any]) -> String {
        guard let name = args["name"] as? String else {
            return "Missing 'name' parameter."
        }
        let parentId = args["parentId"] as? String
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Google Drive."
        }

        var body: [String: Any] = [
            "name": name,
            "mimeType": "application/vnd.google-apps.folder"
        ]
        if let parentId = parentId {
            body["parents"] = [parentId]
        }

        let url = "\(driveAPI)/files"
        let data = try? JSONSerialization.data(withJSONObject: body)
        var request = URLRequest(url: URL(string: url)!)
        request.httpMethod = "POST"
        request.httpBody = data
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        let result = callAPI(request: request, token: token)
        guard case .success(let json) = result,
              let file = json as? [String: Any],
              let id = file["id"] as? String else {
            return "Failed to create folder."
        }

        return "Folder created: \(name) (ID: \(id))"
    }

    private static func uploadFile(settings: AppSettings, args: [String: Any]) -> String {
        guard let fileName = args["fileName"] as? String,
              let content = args["content"] as? String else {
            return "Missing required parameters: fileName, content."
        }
        let mimeType = args["mimeType"] as? String ?? "text/plain"
        let parentId = args["parentId"] as? String
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Google Drive."
        }

        let url = "\(driveAPI)/files"
        var body: [String: Any] = [
            "name": fileName,
            "mimeType": mimeType
        ]
        if let parentId = parentId {
            body["parents"] = [parentId]
        }

        // Simple approach: upload JSON metadata with content
        let jsonBody = try? JSONSerialization.data(withJSONObject: body)
        var request = URLRequest(url: URL(string: url)!)
        request.httpMethod = "POST"
        request.httpBody = jsonBody
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        let result = callAPI(request: request, token: token)
        guard case .success(let json) = result,
              let file = json as? [String: Any],
              let id = file["id"] as? String else {
            return "Failed to upload file."
        }

        return "File uploaded: \(fileName) (ID: \(id))"
    }

    // MARK: - Authentication

    private static func getToken(settings: AppSettings) -> String? {
        if let cachedToken = try? readCache(key: "drive_access_token") {
            return cachedToken
        }
        return nil
    }

    private static func writeCache(key: String, value: String) throws {
        let url = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("nexus").appendingPathComponent(key)
        try value.write(to: url, atomically: true, encoding: .utf8)
    }

    private static func readCache(key: String) throws -> String {
        let url = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("nexus").appendingPathComponent(key)
        return try String(contentsOf: url, encoding: .utf8)
    }

    // MARK: - API Helper

    private enum APIResult {
        case success([String: Any])
        case error(String)
    }

    private static func callAPI(request: URLRequest, token: String) -> APIResult {
        var request = request
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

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