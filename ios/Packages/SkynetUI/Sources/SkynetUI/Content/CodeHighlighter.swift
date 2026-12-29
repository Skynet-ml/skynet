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
        case comment(depth: Int)
        case string(CodeLanguage.Quote, inTag: Bool)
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

        /// Whether the mark comes next, as after a name in JSON, YAML and TOML.
        func isKey(before position: Int, in language: CodeLanguage) -> Bool {
            guard let mark = language.keyMark else { return false }
            var next = position
            while next < bytes.count, bytes[next] == UInt8(ascii: " ") { next += 1 }
            guard next < bytes.count, bytes[next] == mark else { return false }
            // In YAML, `a:b` is a text, for example an address.
            return mark != UInt8(ascii: ":") || !language.hasBareText || next + 1 == bytes.count || isSpace(at: next + 1)
        }

        func isSpace(at position: Int) -> Bool {
            MarkdownLine.isSpace(bytes[position]) || bytes[position] == UInt8(ascii: "\n")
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
        case .comment(let depth):
            readComment(depth: depth, from: output.index, language, &output)
        case .string(let quote, let inTag):
            readString(quote, from: output.index, inTag: inTag, language, &output)
        case .tag:
            readTag(language, &output)
        case .code:
            readCode(language, &output)
        }
    }

    private mutating func readComment(
        depth: Int, from start: Int, _ language: CodeLanguage, _ output: inout Output
    ) {
        guard let marks = language.blockComment else { return }
        var depth = depth
        var position = start
        while position < output.bytes.count {
            if output.has(marks.end, at: position) {
                position += marks.end.count
                depth -= 1
                if depth == 0 {
                    mode = .code
                    return output.add(.comment, to: position)
                }
            } else if language.nestsComments, output.has(marks.start, at: position) {
                position += marks.start.count
                depth += 1
            } else {
                position += 1
            }
        }
        mode = .comment(depth: depth)
        output.add(.comment, to: position)
    }

    private mutating func readString(
        _ quote: CodeLanguage.Quote, from start: Int, inTag: Bool, _ language: CodeLanguage, _ output: inout Output
    ) {
        let after = inTag ? Mode.tag : .code
        var position = start
        while position < output.bytes.count {
            if output.has(quote.mark, at: position) {
                position += quote.mark.count
                mode = after
                return output.add(output.isKey(before: position, in: language) ? .property : .string, to: position)
            }
            if output.bytes[position] == UInt8(ascii: "\n"), !quote.isMultiline {
                // The string has no end, so only this line gets its color.
                mode = after
                return output.add(.string, to: position)
            }
            position += output.bytes[position] == UInt8(ascii: "\\") && quote.hasEscapes ? 2 : 1
        }
        mode = quote.isMultiline ? .string(quote, inTag: inTag) : after
        output.add(.string, to: output.bytes.count)
    }

    private mutating func readTag(_ language: CodeLanguage, _ output: inout Output) {
        let byte = output.bytes[output.index]
        if byte == UInt8(ascii: ">") {
            mode = .code
            output.add(.keyword, to: output.index + 1)
        } else if let quote = language.quotes.first(where: { $0.mark == [byte] }) {
            readString(quote, from: output.index + 1, inTag: true, language, &output)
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

        if let marks = language.blockComment, output.has(marks.start, at: index) {
            return readComment(depth: 1, from: index + marks.start.count, language, &output)
        }
        if language.isMarkup {
            let next = index + 1 < output.bytes.count ? output.bytes[index + 1] : 0
            guard byte == UInt8(ascii: "<"), CodeLanguage.isWord(next) || Array("/!?".utf8).contains(next) else {
                return output.add(.plain, to: index + 1)
            }
            var end = index + 1
            while end < output.bytes.count, !Self.endsTagName(output.bytes[end]) { end += 1 }
            mode = .tag
            return output.add(.keyword, to: end)
        }
        if language.hasBareText, byte == UInt8(ascii: "\\"), index + 1 < output.bytes.count, output.bytes[index + 1] < 0x80 {
            // `\"` outside a string starts no string.
            return output.add(.plain, to: index + 2)
        }
        for mark in language.lineComments where output.has(mark, at: index) && startsComment(at: index, language, output) {
            return output.add(.comment, to: output.lineEnd(from: index))
        }
        if language.hasRegex, let end = regexEnd(from: index, output) { return output.add(.string, to: end) }
        if language.hasLifetimes, let end = characterEnd(from: index, output) { return output.add(.string, to: end) }
        for quote in language.quotes where output.has(quote.mark, at: index) {
            if quote.isApostrophe, index > 0, CodeLanguage.isWord(output.bytes[index - 1]) { break }
            return readString(quote, from: index + quote.mark.count, inTag: false, language, &output)
        }
        if (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(byte) {
            var end = index + 1
            while end < output.bytes.count {
                // `1.5` and `1'000` are one number. `0..<9` and `2.max(3)` are not.
                let isJoined = [UInt8(ascii: "."), UInt8(ascii: "'")].contains(output.bytes[end]) && end + 1 < output.bytes.count
                    && (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(output.bytes[end + 1])
                guard isJoined || CodeLanguage.isWord(output.bytes[end]) else { break }
                end += 1
            }
            return output.add(.number, to: end)
        }
        guard CodeLanguage.isWord(byte) else { return output.add(.plain, to: index + 1) }
        readWord(language, &output)
    }

    private func startsComment(at index: Int, _ language: CodeLanguage, _ output: Output) -> Bool {
        guard index > 0, !output.isSpace(at: index - 1) else { return true }
        let before = output.bytes[index - 1]
        if language.hashNeedsSpace {
            // In a shell, a command can end right before the comment.
            return language.keyMark == nil && Array(";&|()".utf8).contains(before)
        }
        // The address in `url(https://…)` of SCSS.
        return language.keyMark == nil || before != UInt8(ascii: ":")
    }

    /// The end of a regular expression, or `nil` when the `/` divides. A `'` or `/*` in it is no string or comment.
    private func regexEnd(from start: Int, _ output: Output) -> Int? {
        let slash = UInt8(ascii: "/")
        guard output.bytes[start] == slash else { return nil }
        var before = start - 1
        while before >= 0, output.isSpace(at: before) { before -= 1 }
        if before >= 0, !Array("(,=:[!&|?{;+*%~^>".utf8).contains(output.bytes[before]) { return nil }
        var isInClass = false
        var position = start + 1
        while position < min(output.bytes.count, start + 500), output.bytes[position] != UInt8(ascii: "\n") {
            switch output.bytes[position] {
            case UInt8(ascii: "\\"): position += 1
            case UInt8(ascii: "["): isInClass = true
            case UInt8(ascii: "]"): isInClass = false
            case slash where !isInClass:
                position += 1
                while position < output.bytes.count, CodeLanguage.isWord(output.bytes[position]) { position += 1 }
                return position
            default: break
            }
            position += 1
        }
        return nil
    }

    /// The end of a Rust character such as `'"'`, or `nil` for a lifetime.
    private func characterEnd(from start: Int, _ output: Output) -> Int? {
        let quote = UInt8(ascii: "'")
        guard output.bytes[start] == quote, start + 1 < output.bytes.count, output.bytes[start + 1] != quote else { return nil }
        // An escape is not longer than `\u{10FFFF}`. Another character has up to 4 bytes.
        let isEscape = output.bytes[start + 1] == UInt8(ascii: "\\")
        var end = start + (isEscape ? 3 : 2)
        let limit = min(output.bytes.count, start + (isEscape ? 12 : 6))
        while end < limit, isEscape || output.bytes[end] & 0xC0 == 0x80 {
            if output.bytes[end] == quote { break }
            end += 1
        }
        return end < limit && output.bytes[end] == quote ? end + 1 : nil
    }

    private static func endsTagName(_ byte: UInt8) -> Bool {
        byte == UInt8(ascii: ">") || byte == UInt8(ascii: "\n") || MarkdownLine.isSpace(byte)
    }

    private func readWord(_ language: CodeLanguage, _ output: inout Output) {
        let start = output.index
        var end = start + 1
        while end < output.bytes.count, CodeLanguage.isWord(output.bytes[end])
            || language.keyMark != nil && output.bytes[end] == UInt8(ascii: "-") { end += 1 }
        let word = String(decoding: output.bytes[start..<end], as: UTF8.self)
        let kind: CodeToken.Kind = if output.isKey(before: end, in: language) {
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
    /// The characters of a line on the screen. A view of a longer one is wider than the system can draw, so
    /// the line goes on in the next line of the view. A copy has the line as it is.
    static let longestLine = 500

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
        // A comment can stop between the CR and the LF of one line end.
        for index in result.indices.dropLast()
        where result[index].text.utf8.last == UInt8(ascii: "\r") && result[index + 1].text.utf8.first == UInt8(ascii: "\n") {
            result[index] = CodeToken(kind: result[index].kind, text: String(result[index].text.dropLast()))
        }
        if let last = result.popLast() {
            // CR LF is one character, and it is not equal to "\n".
            let text = last.text.utf8.last == UInt8(ascii: "\n") ? String(last.text.dropLast()) : last.text
            if !text.isEmpty { result.append(CodeToken(kind: last.kind, text: text)) }
        }
        result = breakingLongLines(result)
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

    private static func breakingLongLines(_ tokens: [CodeToken]) -> [CodeToken] {
        var (length, longest, hasReturn) = (0, 0, false)
        for token in tokens {
            for byte in token.text.utf8 {
                length = byte == UInt8(ascii: "\n") ? 0 : length + 1
                longest = max(longest, length)
                if byte == UInt8(ascii: "\r") { hasReturn = true }
            }
        }
        guard longest > longestLine || hasReturn else { return tokens }
        var column = 0
        return tokens.map { CodeToken(kind: $0.kind, text: breakingLongLines($0.text, column: &column)) }
    }

    /// - Parameter column: The characters of the line before `text`.
    static func breakingLongLines(_ text: String, column: inout Int) -> String {
        var result = ""
        for character in text {
            if character == "\n" || character == "\r\n" {
                result.append("\n")
                column = 0
                continue
            }
            if column == longestLine {
                result.append("\n")
                column = 0
            }
            result.append(character)
            column += 1
        }
        return result
    }
}
