import SwiftUI

/// Lightweight Markdown renderer tuned for typical LLM output: blocks, GFM tables, and inline styling.
struct MarkdownText: View {
    private let blocks: [Block]
    private let fullWidth: Bool

    init(_ source: String, fullWidth: Bool = false) {
        self.fullWidth = fullWidth
        blocks = Self.parseCached(source)
    }

    @Environment(\.palette) private var palette

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                view(for: block)
            }
        }
        .frame(maxWidth: fullWidth ? .infinity : nil, alignment: .leading)
        .textSelection(.enabled)
    }

    // MARK: - Rendering

    @ViewBuilder
    private func view(for block: Block) -> some View {
        switch block {
        case let .paragraph(text):
            inline(text)
                .font(.body)
                .foregroundStyle(palette.text)
                .lineSpacing(3)
                .fixedSize(horizontal: false, vertical: true)
        case let .heading(level, text):
            inline(text)
                .font(headingFont(level))
                .foregroundStyle(palette.text)
                .padding(.top, level <= 2 ? 4 : 2)
        case let .listItem(marker, indent, text):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(marker)
                    .font(.body.monospacedDigit())
                    .foregroundStyle(palette.mauve)
                inline(text)
                    .font(.body)
                    .foregroundStyle(palette.text)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.leading, CGFloat(indent) * 16)
        case let .quote(text):
            HStack(spacing: 10) {
                RoundedRectangle(cornerRadius: 2)
                    .fill(palette.lavender)
                    .frame(width: 3)
                inline(text)
                    .font(.body.italic())
                    .foregroundStyle(palette.subtext1)
                    .fixedSize(horizontal: false, vertical: true)
            }
        case .rule:
            Rectangle()
                .fill(palette.surface1)
                .frame(height: 1)
                .padding(.vertical, 4)
        case let .code(language, code):
            CodeBlockView(language: language, code: code)
        case let .table(headers, rows):
            tableView(headers: headers, rows: rows)
        }
    }

    private func headingFont(_ level: Int) -> Font {
        switch level {
        case 1: .title2.bold()
        case 2: .title3.bold()
        case 3: .headline
        case 4: .subheadline.bold()
        case 5: .callout.bold()
        default: .caption.bold()
        }
    }

    private func tableView(headers: [String], rows: [[String]]) -> some View {
        let columns = max(headers.count, rows.map(\.count).max() ?? 0)
        let normalizedHeaders = padRow(headers, to: columns)
        let normalizedRows = rows.map { padRow($0, to: columns) }

        return ScrollView(.horizontal, showsIndicators: true) {
            Grid(horizontalSpacing: 0, verticalSpacing: 0) {
                GridRow {
                    ForEach(Array(normalizedHeaders.enumerated()), id: \.offset) { _, cell in
                        inline(cell)
                            .font(.subheadline.bold())
                            .foregroundStyle(palette.text)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 8)
                            .frame(minWidth: 72, alignment: .leading)
                            .background(palette.surface0)
                    }
                }
                .overlay(alignment: .bottom) {
                    Rectangle().fill(palette.surface1).frame(height: 1)
                }

                ForEach(Array(normalizedRows.enumerated()), id: \.offset) { _, row in
                    GridRow {
                        ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                            inline(cell)
                                .font(.subheadline)
                                .foregroundStyle(palette.text)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                                .frame(minWidth: 72, alignment: .leading)
                        }
                    }
                    .overlay(alignment: .bottom) {
                        Rectangle().fill(palette.surface1).frame(height: 1)
                    }
                }
            }
            .overlay {
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .strokeBorder(palette.surface1, lineWidth: 1)
            }
        }
    }

    private func padRow(_ row: [String], to count: Int) -> [String] {
        guard row.count < count else { return Array(row.prefix(count)) }
        return row + Array(repeating: "", count: count - row.count)
    }

    private func inline(_ text: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace,
            failurePolicy: .returnPartiallyParsedIfPossible
        )
        guard var attributed = try? AttributedString(markdown: text, options: options) else {
            return Text(text)
        }
        styleInline(&attributed)
        return Text(attributed)
    }

    private func styleInline(_ attributed: inout AttributedString) {
        for run in attributed.runs {
            let range = run.range
            if let intent = run.inlinePresentationIntent {
                if intent.contains(.code) {
                    attributed[range].font = .system(.subheadline, design: .monospaced)
                    attributed[range].foregroundColor = palette.peach
                    attributed[range].backgroundColor = palette.surface0
                }
                if intent.contains(.strikethrough) {
                    attributed[range].strikethroughStyle = .single
                    attributed[range].foregroundColor = palette.subtext0
                }
            }
            if run.link != nil {
                attributed[range].foregroundColor = palette.blue
                attributed[range].underlineStyle = .single
            }
        }
    }

    // MARK: - Parsing

    enum Block {
        case paragraph(String)
        case heading(Int, String)
        case listItem(marker: String, indent: Int, text: String)
        case quote(String)
        case rule
        case code(language: String, code: String)
        case table(headers: [String], rows: [[String]])
    }

    private final class ParsedMarkdownBox: NSObject {
        let blocks: [Block]
        init(blocks: [Block]) { self.blocks = blocks }
    }

    private static let parseCache: NSCache<NSString, ParsedMarkdownBox> = {
        let cache = NSCache<NSString, ParsedMarkdownBox>()
        cache.countLimit = 48
        return cache
    }()

    static func parseCached(_ source: String) -> [Block] {
        let key = source as NSString
        if let hit = parseCache.object(forKey: key) {
            return hit.blocks
        }
        let blocks = parse(source)
        parseCache.setObject(ParsedMarkdownBox(blocks: blocks), forKey: key)
        return blocks
    }

    static func parse(_ source: String) -> [Block] {
        let rawLines = source.components(separatedBy: "\n")
        var blocks: [Block] = []
        var paragraph: [String] = []
        var codeLines: [String]?
        var codeLanguage = ""
        var index = 0

        func flushParagraph() {
            guard !paragraph.isEmpty else { return }
            blocks.append(.paragraph(paragraph.joined(separator: "\n")))
            paragraph.removeAll()
        }

        while index < rawLines.count {
            let rawLine = rawLines[index]
            let line = rawLine.trimmingCharacters(in: .whitespaces)

            if line.hasPrefix("```") {
                if codeLines != nil {
                    blocks.append(.code(language: codeLanguage, code: codeLines?.joined(separator: "\n") ?? ""))
                    codeLines = nil
                    codeLanguage = ""
                } else {
                    flushParagraph()
                    codeLanguage = String(line.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                    codeLines = []
                }
                index += 1
                continue
            }
            if codeLines != nil {
                codeLines?.append(rawLine)
                index += 1
                continue
            }

            if line.isEmpty {
                flushParagraph()
                index += 1
                continue
            }

            if let table = parseTable(at: index, in: rawLines) {
                flushParagraph()
                blocks.append(.table(headers: table.headers, rows: table.rows))
                index = table.nextIndex
                continue
            }

            if let level = headingLevel(line) {
                flushParagraph()
                let text = String(line.dropFirst(level)).trimmingCharacters(in: .whitespaces)
                blocks.append(.heading(level, text))
            } else if isHorizontalRule(line) {
                flushParagraph()
                blocks.append(.rule)
            } else if line.hasPrefix(">") {
                flushParagraph()
                let quote = parseQuote(at: index, in: rawLines)
                blocks.append(.quote(quote.text))
                index = quote.nextIndex
                continue
            } else if let item = listItem(rawLine) {
                flushParagraph()
                blocks.append(item)
            } else {
                paragraph.append(line)
            }
            index += 1
        }

        flushParagraph()
        if let lines = codeLines {
            blocks.append(.code(language: codeLanguage, code: lines.joined(separator: "\n")))
        }
        return blocks
    }

    // MARK: Table parsing

    private struct TableParseResult {
        let headers: [String]
        let rows: [[String]]
        let nextIndex: Int
    }

    private static func parseTable(at start: Int, in lines: [String]) -> TableParseResult? {
        guard start + 1 < lines.count else { return nil }
        let headerLine = lines[start]
        let separatorLine = lines[start + 1]
        guard looksLikeTableRow(headerLine), isSeparatorRow(separatorLine) else { return nil }

        let headers = splitTableRow(headerLine)
        var rows: [[String]] = []
        var index = start + 2
        while index < lines.count {
            let raw = lines[index]
            let trimmed = raw.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty { break }
            guard looksLikeTableRow(raw), !isSeparatorRow(raw) else { break }
            rows.append(splitTableRow(raw))
            index += 1
        }
        return TableParseResult(headers: headers, rows: rows, nextIndex: index)
    }

    private static func looksLikeTableRow(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.contains("|") else { return false }
        let parts = splitTableRow(line)
        return parts.count >= 1
    }

    private static func isSeparatorRow(_ line: String) -> Bool {
        let cells = splitTableRow(line)
        guard !cells.isEmpty else { return false }
        return cells.allSatisfy { cell in
            let c = cell.trimmingCharacters(in: .whitespaces)
            if c.isEmpty { return true }
            guard c.contains("-") else { return false }
            return c.allSatisfy { $0 == "-" || $0 == ":" || $0 == " " }
        }
    }

    private static func splitTableRow(_ line: String) -> [String] {
        var trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix("|") { trimmed.removeFirst() }
        if trimmed.hasSuffix("|") { trimmed.removeLast() }
        return trimmed.split(separator: "|", omittingEmptySubsequences: false).map {
            String($0).trimmingCharacters(in: .whitespaces)
        }
    }

    // MARK: Quote parsing

    private struct QuoteParseResult {
        let text: String
        let nextIndex: Int
    }

    private static func parseQuote(at start: Int, in lines: [String]) -> QuoteParseResult {
        var parts: [String] = []
        var index = start
        while index < lines.count {
            let raw = lines[index].trimmingCharacters(in: .whitespaces)
            guard raw.hasPrefix(">") else { break }
            var body = String(raw.dropFirst()).trimmingCharacters(in: .whitespaces)
            if body.hasPrefix(">") {
                body = String(body.dropFirst()).trimmingCharacters(in: .whitespaces)
            }
            parts.append(body)
            index += 1
        }
        return QuoteParseResult(text: parts.joined(separator: "\n"), nextIndex: index)
    }

    // MARK: Lists & headings

    private static func headingLevel(_ line: String) -> Int? {
        let hashes = line.prefix(while: { $0 == "#" }).count
        guard (1...6).contains(hashes), line.count > hashes else { return nil }
        let after = line.index(line.startIndex, offsetBy: hashes)
        guard line[after].isWhitespace else { return nil }
        return hashes
    }

    private static func isHorizontalRule(_ line: String) -> Bool {
        let t = line.trimmingCharacters(in: .whitespaces)
        if t == "---" || t == "***" || t == "___" { return true }
        guard t.count >= 3 else { return false }
        let set = Set(t)
        return set.count == 1 && (set.contains("-") || set.contains("*") || set.contains("_"))
    }

    private static func listItem(_ rawLine: String) -> Block? {
        let (indent, content) = leadingIndent(rawLine)
        guard !content.isEmpty else { return nil }

        if let task = taskListItem(content) {
            return .listItem(marker: task.marker, indent: indent, text: task.text)
        }

        guard let first = content.first else { return nil }
        if "-+*".contains(first) {
            var index = content.index(after: content.startIndex)
            while index < content.endIndex, content[index].isWhitespace {
                index = content.index(after: index)
            }
            guard index < content.endIndex else { return nil }
            return .listItem(marker: "•", indent: indent, text: String(content[index...]))
        }

        let digits = content.prefix(while: \.isNumber)
        if !digits.isEmpty, digits.count <= 4 {
            var index = content.index(content.startIndex, offsetBy: digits.count)
            guard index < content.endIndex else { return nil }
            let punct = content[index]
            if punct == "." || punct == ")" {
                index = content.index(after: index)
                while index < content.endIndex, content[index].isWhitespace {
                    index = content.index(after: index)
                }
                guard index < content.endIndex else { return nil }
                return .listItem(marker: "\(digits).", indent: indent, text: String(content[index...]))
            }
        }
        return nil
    }

    private static func leadingIndent(_ rawLine: String) -> (indent: Int, content: String) {
        var spaces = 0
        var index = rawLine.startIndex
        while index < rawLine.endIndex {
            if rawLine[index] == " " {
                spaces += 1
                index = rawLine.index(after: index)
            } else if rawLine[index] == "\t" {
                spaces += 4
                index = rawLine.index(after: index)
            } else {
                break
            }
        }
        let indent = min(spaces / 2, 12)
        return (indent, String(rawLine[index...]))
    }

    private static func taskListItem(_ line: String) -> (marker: String, text: String)? {
        guard line.count >= 4 else { return nil }
        let first = line.first!
        guard "-+*".contains(first) else { return nil }
        var index = line.index(after: line.startIndex)
        while index < line.endIndex, line[index].isWhitespace {
            index = line.index(after: index)
        }
        guard index < line.endIndex, line[index] == "[" else { return nil }
        let bracketStart = index
        guard let close = line[index...].firstIndex(of: "]"), close > bracketStart else { return nil }
        let inside = line[line.index(after: bracketStart)..<close]
        guard inside.count == 1 else { return nil }
        let ch = inside.first!
        guard ch == " " || ch == "x" || ch == "X" else { return nil }
        index = line.index(after: close)
        while index < line.endIndex, line[index].isWhitespace {
            index = line.index(after: index)
        }
        let marker = (ch == "x" || ch == "X") ? "☑" : "☐"
        let text = index < line.endIndex ? String(line[index...]) : ""
        return (marker, text)
    }
}

// MARK: - Code block

struct CodeBlockView: View {
    let language: String
    let code: String
    @Environment(\.palette) private var palette

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(displayLanguage)
                    .font(.caption.monospaced())
                    .foregroundStyle(palette.overlay2)
                Spacer()
                CopyButton(text: code)
                    .font(.caption)
                    .foregroundStyle(palette.overlay2)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(palette.mantle)

            ScrollView(.horizontal, showsIndicators: true) {
                Text(SyntaxHighlighter.highlight(code: code, language: language, palette: palette))
                    .font(.system(.footnote, design: .monospaced))
                    .padding(12)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: true, vertical: false)
            }
        }
        .background(palette.crust)
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(palette.surface0))
    }

    private var displayLanguage: String {
        let trimmed = language.trimmingCharacters(in: .whitespaces)
        return trimmed.isEmpty ? "code" : trimmed
    }
}

// MARK: - Syntax highlighting

private enum SyntaxTokenKind {
    case keyword, string, comment, number, type
}

private enum SyntaxHighlighter {
    static func highlight(code: String, language: String, palette: Palette) -> AttributedString {
        var attributed = AttributedString(code)
        attributed.foregroundColor = palette.text

        let lang = normalizedLanguage(language)
        var painted: [Range<String.Index>] = []

        func mark(_ ranges: [Range<String.Index>], kind: SyntaxTokenKind) {
            for range in ranges {
                guard !overlaps(range, painted) else { continue }
                guard let attrRange = Range<AttributedString.Index>(range, in: attributed) else { continue }
                painted.append(range)
                switch kind {
                case .keyword:
                    attributed[attrRange].foregroundColor = palette.mauve
                case .string:
                    attributed[attrRange].foregroundColor = palette.green
                case .comment:
                    attributed[attrRange].foregroundColor = palette.overlay1
                    attributed[attrRange].inlinePresentationIntent = .emphasized
                case .number:
                    attributed[attrRange].foregroundColor = palette.peach
                case .type:
                    attributed[attrRange].foregroundColor = palette.yellow
                }
            }
        }

        mark(commentPatterns(for: lang).flatMap { regexRanges($0, in: code) }, kind: .comment)
        mark(stringPatterns.flatMap { regexRanges($0, in: code) }, kind: .string)
        mark(regexRanges(#"\b\d+(?:\.\d+)?\b"#, in: code), kind: .number)
        mark(regexRanges(keywordPattern(for: lang), in: code), kind: .keyword)
        if lang == "swift" || lang == "go" || lang == "rust" || lang == "typescript" || lang == "javascript" {
            mark(regexRanges(#"\b[A-Z][a-zA-Z0-9_]{1,}\b"#, in: code), kind: .type)
        }
        return attributed
    }

    private static func normalizedLanguage(_ raw: String) -> String {
        let primary = raw.lowercased().split { $0 == "," || $0 == " " }.first.map(String.init) ?? ""
        switch primary {
        case "js", "jsx": return "javascript"
        case "ts", "tsx": return "typescript"
        case "sh", "shell", "zsh": return "bash"
        case "yml": return "yaml"
        case "py": return "python"
        default: return primary
        }
    }

    private static let stringPatterns = [
        #""(?:\\.|[^"\\])*""#,
        #"'(?:\\.|[^'\\])*'"#,
        #"`(?:\\.|[^`\\])*`"#,
    ]

    private static func commentPatterns(for lang: String) -> [String] {
        switch lang {
        case "python", "bash", "yaml", "ruby":
            return ["#[^\n]*"]
        case "json":
            return []
        default:
            return ["//[^\n]*", "/\\*.*?\\*/"]
        }
    }

    private static func keywordPattern(for lang: String) -> String {
        let words = keywords(for: lang)
        guard !words.isEmpty else { return "(?!)" }
        let escaped = words.map { NSRegularExpression.escapedPattern(for: $0) }
        return "\\b(?:\(escaped.joined(separator: "|")))\\b"
    }

    private static func keywords(for lang: String) -> [String] {
        switch lang {
        case "swift":
            return ["func", "let", "var", "class", "struct", "enum", "import", "return", "if", "else", "guard", "try", "await", "async", "throw", "throws", "protocol", "extension", "private", "public", "internal", "static", "self", "Self", "true", "false", "nil", "switch", "case", "default", "for", "while", "break", "continue", "in", "where", "init", "deinit"]
        case "python":
            return ["def", "class", "import", "from", "if", "elif", "else", "return", "async", "await", "for", "while", "with", "try", "except", "finally", "raise", "pass", "break", "continue", "lambda", "yield", "True", "False", "None", "in", "not", "and", "or"]
        case "javascript", "typescript":
            return ["function", "const", "let", "var", "class", "import", "export", "return", "if", "else", "async", "await", "try", "catch", "finally", "throw", "new", "typeof", "instanceof", "interface", "type", "enum", "extends", "implements", "public", "private", "protected", "true", "false", "null", "undefined", "switch", "case", "break", "continue", "for", "while", "of", "in"]
        case "bash":
            return ["if", "then", "elif", "else", "fi", "for", "do", "done", "case", "esac", "function", "export", "local", "echo", "return", "exit"]
        case "json":
            return ["true", "false", "null"]
        case "go":
            return ["func", "package", "import", "var", "const", "type", "struct", "interface", "return", "if", "else", "range", "for", "switch", "case", "default", "break", "continue", "go", "defer", "map", "chan", "select"]
        case "rust":
            return ["fn", "let", "mut", "pub", "struct", "enum", "impl", "trait", "use", "mod", "return", "if", "else", "match", "loop", "while", "for", "break", "continue", "async", "await", "move", "ref", "true", "false", "Self", "self", "where", "type", "const", "static", "unsafe"]
        case "yaml":
            return ["true", "false", "null"]
        default:
            return ["true", "false", "null", "import", "return", "if", "else", "function", "class", "def", "func"]
        }
    }

    private static func regexRanges(_ pattern: String, in text: String) -> [Range<String.Index>] {
        guard let regex = try? NSRegularExpression(pattern: pattern, options: [.dotMatchesLineSeparators]) else {
            return []
        }
        let ns = text as NSString
        let full = NSRange(location: 0, length: ns.length)
        return regex.matches(in: text, options: [], range: full).compactMap { match in
            Range(match.range, in: text)
        }
    }

    private static func overlaps(_ range: Range<String.Index>, _ others: [Range<String.Index>]) -> Bool {
        others.contains { $0.overlaps(range) }
    }
}