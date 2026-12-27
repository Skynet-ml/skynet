/// A part of code with one color. The texts of all tokens together are the code.
public struct CodeToken: Equatable, Sendable {
    public enum Kind: Equatable, Sendable {
        case plain, keyword, type, function, property, number, string, comment, inserted, deleted
    }

    public let kind: Kind
    public let text: String
}

/// Finds the colors of code in one pass over its bytes, so the time grows only with the size.
///
/// It reads a `CodeText` chunk by chunk and keeps the open comment or string between two chunks.
public struct CodeHighlighter: Sendable {
    private enum Mode {
        case code
        case comment(end: [UInt8])
        case string(end: [UInt8])
        case tag
    }

    private let language: CodeLanguage?
    private var mode = Mode.code

    /// - Parameter language: The word after the fence or a file extension. An unknown one gives no colors.
    public init(language: String) {
        self.language = CodeLanguage.named(language)
    }

    public mutating func tokens(in code: String) -> [CodeToken] {
        guard let language else { return code.isEmpty ? [] : [CodeToken(kind: .plain, text: code)] }
        var output = Output(bytes: Array(code.utf8))
        if language.isDiff {
            Self.readDiff(&output)
        } else {
            while output.index < output.bytes.count { readToken(language, &output) }
        }
        return output.finish()
    }

    /// Joins neighbors of one kind.
    private struct Output {
        let bytes: [UInt8]
        var index = 0
        private var start = 0
        private var kind = CodeToken.Kind.plain
        private var tokens: [CodeToken] = []

        init(bytes: [UInt8]) { self.bytes = bytes }

        mutating func add(_ next: CodeToken.Kind, to end: Int) {
            if next != kind {
                flush()
                kind = next
            }
            index = end
        }

        private mutating func flush() {
            if index > start { tokens.append(CodeToken(kind: kind, text: String(decoding: bytes[start..<index], as: UTF8.self))) }
            start = index
        }

        mutating func finish() -> [CodeToken] {
            flush()
            return tokens
        }

        func has(_ text: [UInt8], at position: Int) -> Bool {
            position + text.count <= bytes.count && bytes[position] == text[0]
                && bytes[position..<position + text.count] == text[...]
        }

        func lineEnd(from position: Int) -> Int {
            bytes[position...].firstIndex(of: UInt8(ascii: "\n")) ?? bytes.count
        }

        /// Whether a `:` or `=` comes next, as after a name in JSON, YAML and TOML.
        func isKey(before position: Int) -> Bool {
            var next = position
            while next < bytes.count, bytes[next] == UInt8(ascii: " ") { next += 1 }
            return next < bytes.count && (bytes[next] == UInt8(ascii: ":") || bytes[next] == UInt8(ascii: "="))
        }
    }

    private static func readDiff(_ output: inout Output) {
        while output.index < output.bytes.count {
            let end = min(output.lineEnd(from: output.index) + 1, output.bytes.count)
            switch output.bytes[output.index] {
            case UInt8(ascii: "+"): output.add(.inserted, to: end)
            case UInt8(ascii: "-"): output.add(.deleted, to: end)
            case UInt8(ascii: "@"): output.add(.keyword, to: end)
            default: output.add(.plain, to: end)
            }
        }
    }

    private mutating func readToken(_ language: CodeLanguage, _ output: inout Output) {
        switch mode {
        case .comment(let end):
            readComment(end, from: output.index, &output)
        case .string(let end):
            readString(end, from: output.index, language, &output)
        case .tag:
            readTag(language, &output)
        case .code:
            readCode(language, &output)
        }
    }

    private mutating func readComment(_ end: [UInt8], from start: Int, _ output: inout Output) {
        var position = start
        while position < output.bytes.count {
            if output.has(end, at: position) {
                mode = .code
                return output.add(.comment, to: position + end.count)
            }
            position += 1
        }
        mode = .comment(end: end)
        output.add(.comment, to: position)
    }

    private mutating func readString(_ end: [UInt8], from start: Int, _ language: CodeLanguage, _ output: inout Output) {
        let after: Mode = if case .tag = mode { .tag } else { .code }
        let isMultiline = end.count == 3 || end == [UInt8(ascii: "`")]
        var position = start
        while position < output.bytes.count {
            if output.has(end, at: position) {
                position += end.count
                mode = after
                return output.add(language.hasKeys && output.isKey(before: position) ? .property : .string, to: position)
            }
            if output.bytes[position] == UInt8(ascii: "\n"), !isMultiline {
                // The string has no end, so only this line gets its color.
                mode = after
                return output.add(.string, to: position)
            }
            position += output.bytes[position] == UInt8(ascii: "\\") && !language.isMarkup ? 2 : 1
        }
        if isMultiline { mode = .string(end: end) }
        output.add(.string, to: output.bytes.count)
    }

    private mutating func readTag(_ language: CodeLanguage, _ output: inout Output) {
        let byte = output.bytes[output.index]
        if byte == UInt8(ascii: ">") {
            mode = .code
            output.add(.keyword, to: output.index + 1)
        } else if byte == UInt8(ascii: "\"") || byte == UInt8(ascii: "'") {
            readString([byte], from: output.index + 1, language, &output)
        } else if CodeLanguage.isWord(byte) {
            var end = output.index
            while end < output.bytes.count, CodeLanguage.isWord(output.bytes[end]) || output.bytes[end] == UInt8(ascii: "-") {
                end += 1
            }
            output.add(.property, to: end)
        } else {
            output.add(.plain, to: output.index + 1)
        }
    }

    private mutating func readCode(_ language: CodeLanguage, _ output: inout Output) {
        let index = output.index
        let byte = output.bytes[index]
        if byte == UInt8(ascii: " ") || byte == UInt8(ascii: "\n") { return output.add(.plain, to: index + 1) }

        if let (start, end) = language.blockComment, output.has(start, at: index) {
            return readComment(end, from: index + start.count, &output)
        }
        if language.isMarkup {
            guard byte == UInt8(ascii: "<") else { return output.add(.plain, to: index + 1) }
            var end = index + 1
            while end < output.bytes.count, !Self.endsTagName(output.bytes[end]) { end += 1 }
            mode = .tag
            return output.add(.keyword, to: end)
        }
        let isAfterWord = index > 0 && CodeLanguage.isWord(output.bytes[index - 1])
        for mark in language.lineComments where output.has(mark, at: index) {
            // In a shell, `#` in a word is no comment.
            if mark == [UInt8(ascii: "#")], index > 0, !MarkdownLine.isSpace(output.bytes[index - 1]),
               output.bytes[index - 1] != UInt8(ascii: "\n") { continue }
            return output.add(.comment, to: output.lineEnd(from: index))
        }
        for quote in language.quotes where output.has(quote, at: index) {
            if language.hasBareText, isAfterWord { break }
            return readString(quote, from: index + quote.count, language, &output)
        }
        if (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) {
            var end = index + 1
            while end < output.bytes.count, CodeLanguage.isWord(output.bytes[end]) || output.bytes[end] == UInt8(ascii: ".") {
                end += 1
            }
            return output.add(.number, to: end)
        }
        guard CodeLanguage.isWord(byte) else { return output.add(.plain, to: index + 1) }
        readWord(language, &output)
    }

    private static func endsTagName(_ byte: UInt8) -> Bool {
        byte == UInt8(ascii: ">") || byte == UInt8(ascii: "\n") || MarkdownLine.isSpace(byte)
    }

    private func readWord(_ language: CodeLanguage, _ output: inout Output) {
        let start = output.index
        var end = start + 1
        while end < output.bytes.count, CodeLanguage.isWord(output.bytes[end])
            || language.hasKeys && output.bytes[end] == UInt8(ascii: "-") { end += 1 }
        let word = String(decoding: output.bytes[start..<end], as: UTF8.self)
        let kind: CodeToken.Kind = if language.hasKeys, output.isKey(before: end) {
            .property
        } else if language.keywords.contains(language.ignoresCase ? word.lowercased() : word) {
            .keyword
        } else if language.hasBareText {
            .plain
        } else if end < output.bytes.count, output.bytes[end] == UInt8(ascii: "(") {
            .function
        } else if (UInt8(ascii: "A")...UInt8(ascii: "Z")).contains(output.bytes[start]) {
            .type
        } else {
            .plain
        }
        output.add(kind, to: end)
    }
}

/// Keeps the tokens of the chunks that did not change, so only the end of a growing code gets new colors.
final class CodeTokenCache {
    private struct Entry {
        let chunk: String
        let tokens: [CodeToken]
        /// The highlighter after this chunk.
        let next: CodeHighlighter
    }

    private var language: String?
    private var entries: [Entry] = []

    /// The tokens for the screen: a chunk has no line end at its end, and each line starts at the left.
    func tokens(for chunks: some Collection<String>, language: String) -> [[CodeToken]] {
        if language != self.language {
            self.language = language
            entries = []
        }
        for (index, chunk) in chunks.enumerated() {
            if index < entries.count {
                if entries[index].chunk == chunk { continue }
                entries.removeSubrange(index...)
            }
            var highlighter = entries.last?.next ?? CodeHighlighter(language: language)
            let tokens = highlighter.tokens(in: chunk)
            entries.append(Entry(chunk: chunk, tokens: Self.display(tokens), next: highlighter))
        }
        return entries.prefix(chunks.count).map(\.tokens)
    }

    private static func display(_ tokens: [CodeToken]) -> [CodeToken] {
        var result = tokens
        if let last = result.popLast() {
            let text = last.text.hasSuffix("\n") ? String(last.text.dropLast()) : last.text
            if !text.isEmpty { result.append(CodeToken(kind: last.kind, text: text)) }
        }
        let text = result.map(\.text).joined()
        guard TextDirection.leftToRight(text) != text else { return result }
        var isLineStart = true
        return result.map { token in
            let parts = token.text.split(separator: "\n", omittingEmptySubsequences: false).enumerated().map { index, part in
                if index > 0 { isLineStart = true }
                guard isLineStart, !part.isEmpty else { return String(part) }
                isLineStart = false
                return "\u{200E}\(part)"
            }
            return CodeToken(kind: token.kind, text: parts.joined(separator: "\n"))
        }
    }
}
