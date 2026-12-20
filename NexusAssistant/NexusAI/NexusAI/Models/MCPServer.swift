import Foundation
import SwiftData

/// A plugin: a remote MCP server (Streamable HTTP transport) whose tools the assistant can call.
@Model
final class MCPServer {
    var id: UUID = UUID()
    var name: String = ""
    /// Full endpoint URL, e.g. http://100.73.71.29:9000/mcp
    var url: String = ""
    /// Optional bearer token sent as `Authorization: Bearer <token>`.
    var authToken: String = ""
    var isEnabled: Bool = true
    var createdAt: Date = Date()

    init(name: String, url: String, authToken: String = "") {
        self.name = name
        self.url = url
        self.authToken = authToken
    }
}
