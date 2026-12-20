import Foundation
import AuthenticationServices
import CryptoKit

/// Gmail integration via Google OAuth2 and Gmail API
/// Requires a Google OAuth client ID and secret configured in Settings
enum GmailTools {
    static let toolNames: Set<String> = [
        "gmail_read_inbox",
        "gmail_search_emails",
        "gmail_send_email",
        "gmail_mark_read",
        "gmail_star_email",
    ]

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "gmail_read_inbox",
                description: "Read recent emails from Gmail inbox.",
                parameters: ToolSchema.object([
                    "maxResults": ToolSchema.number("Maximum number of emails to return (default 10)"),
                    "from": ToolSchema.string("Filter emails from specific sender"),
                ])
            ),
            OllamaTool(
                name: "gmail_search_emails",
                description: "Search Gmail for specific emails.",
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("Search query (e.g. 'from:bob@company.com subject:project')"),
                    "maxResults": ToolSchema.number("Maximum number of results (default 10)"),
                ])
            ),
            OllamaTool(
                name: "gmail_send_email",
                description: "Send an email via Gmail.",
                parameters: ToolSchema.object([
                    "to": ToolSchema.string("Recipient email address"),
                    "subject": ToolSchema.string("Email subject"),
                    "body": ToolSchema.string("Email body text"),
                ])
            ),
            OllamaTool(
                name: "gmail_mark_read",
                description: "Mark an email as read or unread.",
                parameters: ToolSchema.object([
                    "emailId": ToolSchema.string("Gmail message ID"),
                    "isRead": ToolSchema.boolean("Whether to mark as read (true) or unread (false)"),
                ])
            ),
            OllamaTool(
                name: "gmail_star_email",
                description: "Star or unstar an email.",
                parameters: ToolSchema.object([
                    "emailId": ToolSchema.string("Gmail message ID"),
                    "isStarred": ToolSchema.boolean("Whether to star (true) or unstar (false)"),
                ])
            ),
        ]
    }

    private static let gmailAPI = "https://gmail.googleapis.com/gmail/v1/users/me"
    private static let tokenURL = URL(string: "https://oauth2.googleapis.com/token")!

    static func handle(toolName: String, arguments: [String: Any]) -> String {
        let settings = AppSettings.shared

        switch toolName {
        case "gmail_read_inbox":
            return readInbox(settings: settings, args: arguments)
        case "gmail_search_emails":
            return searchEmails(settings: settings, args: arguments)
        case "gmail_send_email":
            return sendEmail(settings: settings, args: arguments)
        case "gmail_mark_read":
            return markEmail(settings: settings, args: arguments, read: true)
        case "gmail_star_email":
            return starEmail(settings: settings, args: arguments, starred: true)
        default:
            return "Unknown Gmail tool: \(toolName)"
        }
    }

    private static func readInbox(settings: AppSettings, args: [String: Any]) -> String {
        let maxResults = Int(args["maxResults"] as? Double ?? 10)
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Gmail. Complete the Google Sign-In flow."
        }

        // Check cache first
        let cacheKey = "gmail_inbox_\(Date().timeIntervalSince1970 / 60).0"
        if let cached = try? readCache(key: cacheKey) {
            return cached
        }

        // Build query
        var query = "is:inbox"
        if let from = args["from"] as? String {
            query += " from:\(from)"
        }

        return listMessages(settings: settings, query: query, maxResults: maxResults, token: token)
    }

    private static func searchEmails(settings: AppSettings, args: [String: Any]) -> String {
        guard let query = args["query"] as? String else {
            return "Missing 'query' parameter"
        }
        let maxResults = Int(args["maxResults"] as? Double ?? 10)
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Gmail. Complete the Google Sign-In flow."
        }
        return listMessages(settings: settings, query: query, maxResults: maxResults, token: token)
    }

    private static func listMessages(settings: AppSettings, query: String, maxResults: Int, token: String) -> String {
        guard let url = URL(string: "\(gmailAPI)/messages?q=\(query)&maxResults=\(maxResults)") else {
            return "Invalid URL"
        }

        var request = URLRequest(url: url)
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

        do {
            let (data, _) = try request.data()
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            let messages = json?["messages"] as? [[String: Any]] ?? []

            if messages.isEmpty {
                return "No emails found matching: \(query)"
            }

            var results = "Found \(messages.count) email(s):\n\n"
            for i in 0..<min(5, messages.count) {
                let msg = messages[i]
                let id = msg["id"] as? String ?? "unknown"
                let snippet = msg["snippet"] as? String ?? ""
                results += "• [\(id)] \(snippet.prefix(100))\n\n"
            }

            if messages.count > 5 {
                results += "... and \(messages.count - 5) more."
            }

            return results
        } catch {
            return "Failed to fetch Gmail messages: \(error.localizedDescription)"
        }
    }

    private static func sendEmail(settings: AppSettings, args: [String: Any]) -> String {
        guard let to = args["to"] as? String,
              let subject = args["subject"] as? String,
              let body = args["body"] as? String else {
            return "Missing required parameters: to, subject, body"
        }
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Gmail."
        }

        let emailBody = """
From: me
To: \(to)
Subject: \(subject)

\(body)
"""
        let encoded = Data(emailBody.utf8).base64EncodedString()

        let url = URL(string: "\(gmailAPI)/messages/send")!
        let jsonBody = ["raw": encoded]
        let bodyData = try? JSONSerialization.data(withJSONObject: jsonBody)

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = bodyData
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        do {
            let (data, _) = try request.data()
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            let id = json?["id"] as? String ?? "unknown"
            return "Email sent successfully to \(to). Message ID: \(id)"
        } catch {
            return "Failed to send email: \(error.localizedDescription)"
        }
    }

    private static func markEmail(settings: AppSettings, args: [String: Any], read: Bool) -> String {
        guard let id = args["emailId"] as? String else {
            return "Missing 'emailId' parameter"
        }
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Gmail."
        }

        let label = read ? "UNREAD" : "READ"
        let url = URL(string: "\(gmailAPI)/messages/\(id)/modify")!
        let jsonBody = ["removeLabelIds": [label]]
        let bodyData = try? JSONSerialization.data(withJSONObject: jsonBody)

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = bodyData
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        do {
            try request.data()
            return "Email \(id) marked as \(read ? "read" : "unread")."
        } catch {
            return "Failed to mark email: \(error.localizedDescription)"
        }
    }

    private static func starEmail(settings: AppSettings, args: [String: Any], starred: Bool) -> String {
        guard let id = args["emailId"] as? String else {
            return "Missing 'emailId' parameter"
        }
        guard let token = getToken(settings: settings) else {
            return "Not authenticated with Gmail."
        }

        let label = starred ? "STARRED" : ""
        let url = URL(string: "\(gmailAPI)/messages/\(id)/modify")!
        let jsonBody = [
            "addLabelIds": starred ? [label] : [],
            "removeLabelIds": starred ? [] : [label]
        ]
        let bodyData = try? JSONSerialization.data(withJSONObject: jsonBody)

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.httpBody = bodyData
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")

        do {
            try request.data()
            return "Email \(id) \(starred ? "starred" : "unstarred")."
        } catch {
            return "Failed to star email: \(error.localizedDescription)"
        }
    }

    // MARK: - OAuth2 Token Management

    private static func getToken(settings: AppSettings) -> String? {
        // Check for cached token first
        if let cachedToken = try? readCache(key: "gmail_access_token") {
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
}

// URLRequest convenience method for API calls
extension URLRequest {
    func data() throws -> (Data, HTTPURLResponse) {
        let semaphore = DispatchSemaphore(value: 0)
        var resultData: Data?
        var resultResponse: HTTPURLResponse?
        var resultError: Error?

        let task = URLSession.shared.dataTask(with: self) { data, response, error in
            resultData = data
            resultResponse = response as? HTTPURLResponse
            resultError = error
            semaphore.signal()
        }
        task.resume()
        semaphore.wait()

        if let error = resultError {
            throw error
        }
        guard let data = resultData, let response = resultResponse else {
            throw NSError(domain: "GmailTools", code: -1, userInfo: [NSLocalizedDescriptionKey: "No data or response"])
        }
        return (data, response)
    }
}