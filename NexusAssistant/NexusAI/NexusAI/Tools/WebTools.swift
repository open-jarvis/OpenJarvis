import Foundation

enum WebTools {
    nonisolated private static let safariUserAgent =
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"

    nonisolated private static let urlSession: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 15
        config.httpShouldSetCookies = false
        return URLSession(configuration: config)
    }()

    static var definitions: [OllamaTool] {
        [
            OllamaTool(
                name: "web_search",
                description: """
                Search the public web for current information: prices, news, events, business hours, \
                weather, and anything not in your training data. Returns titles, URLs, and short snippets.
                """,
                parameters: ToolSchema.object([
                    "query": ToolSchema.string("Search query"),
                    "max_results": ToolSchema.number("Maximum results to return (default 6)"),
                ], required: ["query"])
            ),
            OllamaTool(
                name: "fetch_webpage",
                description: """
                Fetch and read the text content of a web page URL. Use after web_search when you need \
                full article or product page details. Detects product prices when present.
                """,
                parameters: ToolSchema.object([
                    "url": ToolSchema.string("Full HTTP or HTTPS URL to fetch"),
                    "max_chars": ToolSchema.number("Maximum characters of body text to return (default 6000, max 12000)"),
                ], required: ["url"])
            ),
        ]
    }

    nonisolated static func handles(_ name: String) -> Bool {
        name == "web_search" || name == "fetch_webpage"
    }

    nonisolated static func execute(name: String, arguments: [String: JSONValue]) async -> ToolOutcome {
        switch name {
        case "web_search":
            return await runWebSearch(arguments)
        case "fetch_webpage":
            return await runFetchWebpage(arguments)
        default:
            return ("Unknown web tool \"\(name)\".", "Unknown tool")
        }
    }

    // MARK: - web_search

    nonisolated private static func runWebSearch(_ arguments: [String: JSONValue]) async -> ToolOutcome {
        guard let query = arguments["query"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !query.isEmpty else {
            return ("Error: query is required.", "Web search failed")
        }
        let maxResults = clampInt(arguments["max_results"]?.doubleValue, default: 6, min: 1, max: 20)
        let activity = "Searched the web for “\(query)”"

        let searxBase = await MainActor.run { AppSettings.shared.searxngURL.trimmingCharacters(in: .whitespacesAndNewlines) }
        if !searxBase.isEmpty, let outcome = await searchSearXNG(query: query, base: searxBase, maxResults: maxResults) {
            return (outcome, activity)
        }
        let ddg = await searchDuckDuckGo(query: query, maxResults: maxResults)
        return (ddg, activity)
    }

    nonisolated private static func searchSearXNG(query: String, base: String, maxResults: Int) async -> String? {
        guard var components = normalizedBaseComponents(base, path: "search") else { return nil }
        components.queryItems = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "format", value: "json"),
            URLQueryItem(name: "safesearch", value: "0"),
        ]
        guard let url = components.url else { return nil }

        let data: Data
        do {
            data = try await httpGet(url: url)
        } catch {
            return nil
        }

        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }

        var sections: [String] = []

        if let answers = json["answers"] as? [Any] {
            let texts = answers.compactMap { answerText($0) }
            if !texts.isEmpty {
                sections.append("Answers:\n" + texts.map { "• \($0)" }.joined(separator: "\n"))
            }
        }
        if let infoboxes = json["infoboxes"] as? [Any] {
            let texts = infoboxes.compactMap { infoboxText($0) }
            if !texts.isEmpty {
                sections.append("Info:\n" + texts.joined(separator: "\n\n"))
            }
        }

        let rawResults = (json["results"] as? [[String: Any]]) ?? []
        var lines: [String] = []
        for (index, item) in rawResults.prefix(maxResults).enumerated() {
            let title = (item["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "(no title)"
            let url = (item["url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            var snippet = (item["content"] as? String) ?? (item["snippet"] as? String) ?? ""
            snippet = truncateSnippet(snippet, limit: 300)
            var block = "\(index + 1). \(title)"
            if !url.isEmpty { block += "\n   URL: \(url)" }
            if !snippet.isEmpty { block += "\n   \(snippet)" }
            if let published = item["publishedDate"] as? String, !published.isEmpty {
                block += "\n   Published: \(published)"
            }
            lines.append(block)
        }

        if lines.isEmpty && sections.isEmpty {
            return nil
        }
        if !lines.isEmpty {
            sections.append(lines.joined(separator: "\n\n"))
        }
        return sections.joined(separator: "\n\n")
    }

    nonisolated private static func searchDuckDuckGo(query: String, maxResults: Int) async -> String {
        guard var components = URLComponents(string: "https://html.duckduckgo.com/html/") else {
            return "Error: could not build DuckDuckGo URL."
        }
        components.queryItems = [URLQueryItem(name: "q", value: query)]
        guard let url = components.url else {
            return "Error: could not build DuckDuckGo URL."
        }

        let data: Data
        do {
            data = try await httpPostForm(url: url, query: query)
        } catch {
            return "Error: DuckDuckGo search failed (\(error))."
        }

        guard let html = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            return "Error: could not decode DuckDuckGo response."
        }

        let parsed = parseDuckDuckGoHTML(html, maxResults: maxResults)
        if parsed.isEmpty {
            return "No results found for “\(query)”."
        }
        return parsed.enumerated().map { index, row in
            var block = "\(index + 1). \(row.title)"
            block += "\n   URL: \(row.url)"
            if !row.snippet.isEmpty { block += "\n   \(row.snippet)" }
            return block
        }.joined(separator: "\n\n")
    }

    nonisolated private struct DuckDuckGoRow: Sendable {
        let title: String
        let url: String
        let snippet: String
    }

    nonisolated private static func parseDuckDuckGoHTML(_ html: String, maxResults: Int) -> [DuckDuckGoRow] {
        let ns = html as NSString
        let fullRange = NSRange(location: 0, length: ns.length)

        guard let linkRegex = try? NSRegularExpression(pattern: #"<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) else {
            return []
        }
        let linkMatches = linkRegex.matches(in: html, options: [], range: fullRange)

        var snippets: [String] = []
        if let snippetRegex = try? NSRegularExpression(pattern: #"<(?:a|div)[^>]*class="result__snippet"[^>]*>(.*?)</(?:a|div)>"#, options: [.caseInsensitive, .dotMatchesLineSeparators]) {
            for match in snippetRegex.matches(in: html, options: [], range: fullRange) {
                guard match.numberOfRanges > 1 else { continue }
                let raw = ns.substring(with: match.range(at: 1))
                snippets.append(stripHTMLTags(raw).trimmingCharacters(in: .whitespacesAndNewlines))
            }
        }

        var rows: [DuckDuckGoRow] = []
        for (index, match) in linkMatches.enumerated() {
            guard index < maxResults, match.numberOfRanges > 2 else { break }
            let href = ns.substring(with: match.range(at: 1))
            let hrefLower = href.lowercased()
            if hrefLower.contains("y.js") || hrefLower.contains("ad_provider") {
                continue
            }
            let titleHTML = ns.substring(with: match.range(at: 2))
            let title = decodeHTMLEntities(stripHTMLTags(titleHTML)).trimmingCharacters(in: .whitespacesAndNewlines)
            guard let resolved = decodeDuckDuckGoHref(href) else { continue }
            let snippet = index < snippets.count ? truncateSnippet(snippets[index], limit: 300) : ""
            rows.append(DuckDuckGoRow(title: title.isEmpty ? resolved.absoluteString : title, url: resolved.absoluteString, snippet: snippet))
        }
        return rows
    }

    nonisolated private static func decodeDuckDuckGoHref(_ href: String) -> URL? {
        var absolute = href
        if absolute.hasPrefix("//") {
            absolute = "https:" + absolute
        }
        guard let components = URLComponents(string: absolute),
              let host = components.host?.lowercased() else {
            if let direct = URL(string: href), href.lowercased().hasPrefix("http") { return direct }
            return URL(string: absolute)
        }
        if host.contains("duckduckgo.com") {
            guard let items = components.queryItems,
                  let uddg = items.first(where: { $0.name == "uddg" })?.value,
                  let decoded = uddg.removingPercentEncoding, !decoded.isEmpty,
                  let url = URL(string: decoded) else {
                return nil
            }
            return url
        }
        if let direct = URL(string: href), href.lowercased().hasPrefix("http") { return direct }
        return URL(string: absolute)
    }

    // MARK: - fetch_webpage

    nonisolated private static func runFetchWebpage(_ arguments: [String: JSONValue]) async -> ToolOutcome {
        guard let rawURL = arguments["url"]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !rawURL.isEmpty else {
            return ("Error: url is required.", "Could not read page")
        }
        let maxChars = clampInt(arguments["max_chars"]?.doubleValue, default: 6000, min: 500, max: 12000)

        var urlString = rawURL
        if !urlString.contains("://") { urlString = "https://" + urlString }
        guard let url = URL(string: urlString), let scheme = url.scheme?.lowercased(), ["http", "https"].contains(scheme) else {
            return ("Error: invalid URL \"\(rawURL)\".", "Could not read page")
        }

        let host = url.host ?? url.absoluteString
        let activity = "Read \(host)"

        let data: Data
        do {
            data = try await httpGet(url: url)
        } catch {
            return ("Error: could not fetch page (\(error)).", activity)
        }

        let mime = sniffMIME(data: data, url: url)
        if !mime.lowercased().contains("html") {
            let text = String(data: data, encoding: .utf8)
                ?? String(data: data, encoding: .isoLatin1)
                ?? ""
            let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
            if body.isEmpty {
                return ("Error: empty response (\(mime)).", activity)
            }
            return (truncateBody(body, maxChars: maxChars), activity)
        }

        guard let html = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) else {
            return ("Error: could not decode HTML.", activity)
        }

        var output: [String] = []
        if let price = extractPrice(fromHTML: html) {
            output.append(price)
        }
        if let title = extractHTMLTitle(html) {
            output.append("Title: \(title)")
        }
        let text = htmlToPlainText(html)
        output.append(text.isEmpty ? "(No readable text on page.)" : text)
        let combined = output.joined(separator: "\n\n")
        return (truncateBody(combined, maxChars: maxChars), activity)
    }

    // MARK: - HTTP

    nonisolated private static func httpGet(url: URL) async throws -> Data {
        var request = URLRequest(url: url)
        request.httpMethod = "GET"
        request.setValue(safariUserAgent, forHTTPHeaderField: "User-Agent")
        request.setValue("text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8", forHTTPHeaderField: "Accept")
        let (data, response) = try await urlSession.data(for: request)
        if let http = response as? HTTPURLResponse, !(200 ... 399).contains(http.statusCode) {
            throw URLError(.badServerResponse)
        }
        return data
    }

    nonisolated private static func httpPostForm(url: URL, query: String) async throws -> Data {
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue(safariUserAgent, forHTTPHeaderField: "User-Agent")
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        let body = "q=\(formEncode(query))"
        request.httpBody = body.data(using: .utf8)
        let (data, response) = try await urlSession.data(for: request)
        if let http = response as? HTTPURLResponse, !(200 ... 399).contains(http.statusCode) {
            throw URLError(.badServerResponse)
        }
        return data
    }

    nonisolated private static func formEncode(_ value: String) -> String {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-_.~")
        return value.addingPercentEncoding(withAllowedCharacters: allowed) ?? value
    }

    // MARK: - HTML processing

    nonisolated private static func htmlToPlainText(_ html: String) -> String {
        var work = html
        work = replaceBlock(work, pattern: #"(?is)<script[^>]*>.*?</script>"#)
        work = replaceBlock(work, pattern: #"(?is)<style[^>]*>.*?</style>"#)
        work = replaceBlock(work, pattern: #"(?is)<noscript[^>]*>.*?</noscript>"#)
        work = replaceBlock(work, pattern: #"(?is)<svg[^>]*>.*?</svg>"#)
        work = replaceBlock(work, pattern: #"(?is)<head[^>]*>.*?</head>"#)
        work = replaceBlock(work, pattern: #"(?is)<nav[^>]*>.*?</nav>"#)
        work = replaceBlock(work, pattern: #"(?is)<footer[^>]*>.*?</footer>"#)

        work = replaceBlock(work, pattern: #"(?i)<br\s*/?>"#, template: "\n")
        for tag in ["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "div"] {
            work = work.replacingOccurrences(of: "</\(tag)>", with: "\n", options: .caseInsensitive)
        }

        work = stripHTMLTags(work)
        work = decodeHTMLEntities(work)
        work = collapseWhitespace(work)
        return work.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    nonisolated private static func replaceBlock(_ text: String, pattern: String, template: String = " ") -> String {
        guard let regex = try? NSRegularExpression(pattern: pattern, options: []) else { return text }
        let range = NSRange(text.startIndex..., in: text)
        return regex.stringByReplacingMatches(in: text, options: [], range: range, withTemplate: template)
    }

    nonisolated private static func stripHTMLTags(_ html: String) -> String {
        guard let regex = try? NSRegularExpression(pattern: "<[^>]+>", options: []) else { return html }
        let range = NSRange(html.startIndex..., in: html)
        return regex.stringByReplacingMatches(in: html, options: [], range: range, withTemplate: " ")
    }

    nonisolated private static func extractHTMLTitle(_ html: String) -> String? {
        guard let regex = try? NSRegularExpression(pattern: #"(?is)<title[^>]*>(.*?)</title>"#, options: []) else { return nil }
        let range = NSRange(html.startIndex..., in: html)
        guard let match = regex.firstMatch(in: html, options: [], range: range), match.numberOfRanges > 1 else { return nil }
        let raw = (html as NSString).substring(with: match.range(at: 1))
        let title = decodeHTMLEntities(stripHTMLTags(raw)).trimmingCharacters(in: .whitespacesAndNewlines)
        return title.isEmpty ? nil : title
    }

    nonisolated private static func extractPrice(fromHTML html: String) -> String? {
        var amount: String?
        var currency: String?

        if let metaAmount = firstMetaContent(html, names: ["og:price:amount", "product:price:amount"]) {
            amount = metaAmount
        }
        if let metaCurrency = firstMetaContent(html, names: ["og:price:currency", "product:price:currency"]) {
            currency = metaCurrency
        }

        if amount == nil || currency == nil {
            if let jsonLD = extractJSONLDBlocks(html) {
                for object in jsonLD {
                    if amount == nil, let p = object["price"] {
                        amount = jsonPrimitiveString(p)
                    }
                    if currency == nil, let c = object["priceCurrency"] as? String {
                        currency = c
                    }
                    if let offers = object["offers"] as? [String: Any] {
                        if amount == nil, let p = offers["price"] { amount = jsonPrimitiveString(p) }
                        if currency == nil, let c = offers["priceCurrency"] as? String { currency = c }
                    }
                }
            }
        }

        guard let amount, !amount.isEmpty else { return nil }
        if let currency, !currency.isEmpty {
            return "Detected price: \(amount) \(currency)"
        }
        return "Detected price: \(amount)"
    }

    nonisolated private static func firstMetaContent(_ html: String, names: [String]) -> String? {
        for name in names {
            let pattern = #"(?is)<meta[^>]*(?:property|name)=["']\#(NSRegularExpression.escapedPattern(for: name))["'][^>]*content=["']([^"']*)["'][^>]*>"#
            if let regex = try? NSRegularExpression(pattern: pattern, options: []),
               let match = regex.firstMatch(in: html, options: [], range: NSRange(html.startIndex..., in: html)),
               match.numberOfRanges > 1 {
                return (html as NSString).substring(with: match.range(at: 1))
            }
            let pattern2 = #"(?is)<meta[^>]*content=["']([^"']*)["'][^>]*(?:property|name)=["']\#(NSRegularExpression.escapedPattern(for: name))["'][^>]*>"#
            if let regex = try? NSRegularExpression(pattern: pattern2, options: []),
               let match = regex.firstMatch(in: html, options: [], range: NSRange(html.startIndex..., in: html)),
               match.numberOfRanges > 1 {
                return (html as NSString).substring(with: match.range(at: 1))
            }
        }
        return nil
    }

    nonisolated private static func extractJSONLDBlocks(_ html: String) -> [[String: Any]]? {
        guard let regex = try? NSRegularExpression(pattern: #"(?is)<script[^>]*type=["']application/ld\+json["'][^>]*>(.*?)</script>"#, options: []) else {
            return nil
        }
        let ns = html as NSString
        let range = NSRange(html.startIndex..., in: html)
        var objects: [[String: Any]] = []
        for match in regex.matches(in: html, options: [], range: range) {
            guard match.numberOfRanges > 1 else { continue }
            let jsonText = ns.substring(with: match.range(at: 1))
            guard let data = jsonText.data(using: .utf8),
                  let json = try? JSONSerialization.jsonObject(with: data) else { continue }
            flattenJSONLD(json, into: &objects)
        }
        return objects.isEmpty ? nil : objects
    }

    nonisolated private static func flattenJSONLD(_ json: Any, into array: inout [[String: Any]]) {
        if let dict = json as? [String: Any] {
            array.append(dict)
            if let graph = dict["@graph"] as? [Any] {
                for item in graph { flattenJSONLD(item, into: &array) }
            }
        } else if let list = json as? [Any] {
            for item in list { flattenJSONLD(item, into: &array) }
        }
    }

    nonisolated private static func jsonPrimitiveString(_ value: Any) -> String? {
        switch value {
        case let s as String: return s
        case let n as NSNumber: return n.stringValue
        case let d as Double: return String(d)
        case let i as Int: return String(i)
        default: return nil
        }
    }

    nonisolated private static func decodeHTMLEntities(_ text: String) -> String {
        var result = text
        let named: [(String, String)] = [
            ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", "\""), ("&apos;", "'"),
            ("&nbsp;", " "), ("&ndash;", "–"), ("&mdash;", "—"), ("&hellip;", "…"),
        ]
        for (entity, char) in named {
            result = result.replacingOccurrences(of: entity, with: char, options: .caseInsensitive)
        }

        guard let decimal = try? NSRegularExpression(pattern: #"&#(\d+);"#, options: []) else { return result }
        let ns = result as NSString
        var decoded = result
        for match in decimal.matches(in: result, options: [], range: NSRange(location: 0, length: ns.length)).reversed() {
            guard match.numberOfRanges > 1, let code = Int(ns.substring(with: match.range(at: 1))),
                  let scalar = UnicodeScalar(code) else { continue }
            decoded = (decoded as NSString).replacingCharacters(in: match.range, with: String(Character(scalar)))
        }

        guard let hex = try? NSRegularExpression(pattern: #"&#x([0-9a-fA-F]+);"#, options: []) else { return decoded }
        let ns2 = decoded as NSString
        for match in hex.matches(in: decoded, options: [], range: NSRange(location: 0, length: ns2.length)).reversed() {
            guard match.numberOfRanges > 1, let code = Int(ns2.substring(with: match.range(at: 1)), radix: 16),
                  let scalar = UnicodeScalar(code) else { continue }
            decoded = (decoded as NSString).replacingCharacters(in: match.range, with: String(Character(scalar)))
        }
        return decoded
    }

    nonisolated private static func collapseWhitespace(_ text: String) -> String {
        var lines: [String] = []
        for line in text.components(separatedBy: .newlines) {
            let trimmed = line
                .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { lines.append(trimmed) }
        }
        return lines.joined(separator: "\n")
    }

    nonisolated private static func sniffMIME(data: Data, url: URL) -> String {
        if url.pathExtension.lowercased() == "json" { return "application/json" }
        if data.count >= 2 {
            if data[0] == 0x7B || data[0] == 0x5B { return "application/json" }
        }
        if let prefix = String(data: data.prefix(256), encoding: .utf8)?.lowercased(), prefix.contains("<html") || prefix.contains("<!doctype") {
            return "text/html"
        }
        return "text/plain"
    }

    // MARK: - SearXNG helpers

    nonisolated private static func answerText(_ value: Any) -> String? {
        if let s = value as? String { return s.trimmingCharacters(in: .whitespacesAndNewlines) }
        if let dict = value as? [String: Any] {
            for key in ["answer", "text", "content", "snippet"] {
                if let s = dict[key] as? String, !s.isEmpty { return s }
            }
        }
        return nil
    }

    nonisolated private static func infoboxText(_ value: Any) -> String? {
        guard let dict = value as? [String: Any] else { return nil }
        var parts: [String] = []
        if let title = dict["infobox"] as? String ?? dict["title"] as? String, !title.isEmpty {
            parts.append(title)
        }
        if let content = dict["content"] as? String, !content.isEmpty {
            parts.append(stripHTMLTags(content))
        } else if let urls = dict["urls"] as? [[String: Any]] {
            for item in urls {
                if let title = item["title"] as? String, let url = item["url"] as? String {
                    parts.append("\(title): \(url)")
                }
            }
        }
        let joined = parts.joined(separator: "\n")
        return joined.isEmpty ? nil : joined
    }

    // MARK: - Shared helpers

    nonisolated private static func normalizedBaseComponents(_ base: String, path: String) -> URLComponents? {
        var raw = base.trimmingCharacters(in: .whitespacesAndNewlines)
        while raw.hasSuffix("/") { raw.removeLast() }
        if !raw.contains("://") { raw = "http://" + raw }
        guard var components = URLComponents(string: raw) else { return nil }
        let suffix = path.hasPrefix("/") ? path : "/" + path
        var combined = components.path
        if combined.hasSuffix("/") { combined.removeLast() }
        combined += suffix
        components.path = combined.isEmpty ? suffix : combined
        return components
    }

    nonisolated private static func truncateSnippet(_ text: String, limit: Int) -> String {
        let trimmed = text.replacingOccurrences(of: "\n", with: " ").trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count > limit else { return trimmed }
        return String(trimmed.prefix(limit)) + "…"
    }

    nonisolated private static func truncateBody(_ text: String, maxChars: Int) -> String {
        guard text.count > maxChars else { return text }
        return String(text.prefix(maxChars)) + "\n…(truncated)"
    }

    nonisolated private static func clampInt(_ value: Double?, default defaultValue: Int, min minValue: Int, max maxValue: Int) -> Int {
        let v = value.map { Int($0.rounded()) } ?? defaultValue
        return Swift.min(Swift.max(v, minValue), maxValue)
    }
}