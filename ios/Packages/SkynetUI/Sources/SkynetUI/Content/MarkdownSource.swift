/// The text that goes to cmark, with marks for what cmark does not know.
///
/// - A formula becomes a code span, so that cmark does not read its `\` and `_`.
/// - `]:` gets a mark, so that `[label]: url` stays text. An open `[` becomes the same mark.
/// - At the end of a text that streams, open styles close and an open link shows its label.
///
/// The marks are Unicode noncharacters. `clean` removes them again.
struct MarkdownSource {
    static let definitionMark: [UInt8] = [0xEF, 0xB7, 0x90] // U+FDD0
    static let mathStart: [UInt8] = [0xEF, 0xB7, 0x91] // U+FDD1
    static let mathEnd: [UInt8] = [0xEF, 0xB7, 0x92] // U+FDD2

    private(set) var output: [UInt8] = []
    private let input: ArraySlice<UInt8>
    private let isStreaming: Bool
    private var index: Int
    /// The end of the paragraph around `index`. No span goes across it.
    private var paragraphEnd: Int
    /// Closers that the rest of this paragraph does not have. Without it, each opener searches again.
    private var missing: Set<[UInt8]> = []
    private var fence: MarkdownLine.Fence?

    private struct OpenStyle {
        let character: UInt8
        var count: Int
        /// Where its text starts in the output.
        var start: Int
    }

    private var styles: [OpenStyle] = []
    /// The places of each `[` or `![` without its end.
    private var brackets: [Range<Int>] = []

    /// More text can come at the end of this paragraph.
    private var canGrow: Bool { isStreaming && paragraphEnd == input.endIndex }

    init(_ input: ArraySlice<UInt8>, isStreaming: Bool) {
        self.input = input
        self.isStreaming = isStreaming
        index = input.startIndex
        paragraphEnd = input.startIndex
        output.reserveCapacity(input.count + 64)
        while index < input.endIndex { readLine() }
        if isStreaming, fence == nil { closeOpenSpans() }
    }

    static func clean(_ text: String) -> String {
        guard text.utf8.contains(0xEF) else { return text }
        let bytes = Array(text.utf8)
        var result: [UInt8] = []
        result.reserveCapacity(bytes.count)
        var index = 0
        while index < bytes.count {
            let mark = bytes[index...].prefix(3)
            if mark == definitionMark[...] {
                index += 3
            } else if mark == mathStart[...] {
                if result.last == UInt8(ascii: "`") { result.removeLast() }
                index += 3
            } else if mark == mathEnd[...] {
                index += 3
                if index < bytes.count, bytes[index] == UInt8(ascii: "`") { index += 1 }
            } else {
                result.append(bytes[index])
                index += 1
            }
        }
        return String(decoding: result, as: UTF8.self)
    }

    private mutating func readLine() {
        let lineEnd = input[index...].firstIndex(of: UInt8(ascii: "\n")).map { $0 + 1 } ?? input.endIndex
        var line = MarkdownLine(input[index..<lineEnd].prefix { $0 != UInt8(ascii: "\n") })
        // A fence in a list or a quote.
        while let first = line.content.first {
            if first == UInt8(ascii: ">") {
                line = MarkdownLine(line.content.dropFirst())
            } else if fence == nil, let marker = line.listMarker, !marker.isEmpty {
                line = MarkdownLine(line.content.drop { !MarkdownLine.isSpace($0) })
            } else {
                break
            }
        }
        let wasFence = fence
        if let open = fence {
            if line.content.count >= open.count, line.content.allSatisfy({ $0 == open.character }) { fence = nil }
        } else {
            fence = line.fence
        }
        if wasFence != nil || fence != nil {
            output.append(contentsOf: input[index..<lineEnd])
            index = lineEnd
            endParagraph(at: lineEnd)
            return
        }
        if index >= paragraphEnd { startParagraph() }
        let textStart = line.content.startIndex
        output.append(contentsOf: input[index..<textStart])
        index = textStart
        while index < lineEnd { readInline(lineEnd: lineEnd) }
    }

    private mutating func endParagraph(at end: Int) {
        paragraphEnd = end
        styles = []
        brackets = []
        missing = []
    }

    private mutating func startParagraph() {
        var end = index
        while end < input.endIndex {
            let next = input[end...].firstIndex(of: UInt8(ascii: "\n")).map { $0 + 1 } ?? input.endIndex
            var line = MarkdownLine(input[end..<next].prefix { $0 != UInt8(ascii: "\n") })
            while line.isQuote { line = MarkdownLine(line.content.dropFirst()) }
            if end > index, line.isBlank || line.fence != nil || line.isHeading || line.listMarker != nil { break }
            end = next
        }
        endParagraph(at: end)
    }

    private mutating func readInline(lineEnd: Int) {
        let isLast = canGrow && index + 1 == paragraphEnd
        switch input[index] {
        case UInt8(ascii: "\\"):
            let next = index + 1 < paragraphEnd ? input[index + 1] : 0
            if next == UInt8(ascii: "("), copyMath(closer: Array("\\)".utf8)) { return }
            if next == UInt8(ascii: "["), copyMath(closer: Array("\\]".utf8)) { return }
            if isLast { hold() } else { copy(to: min(index + 2, paragraphEnd)) }
        case UInt8(ascii: "$"):
            if input[index..<paragraphEnd].starts(with: Array("$$".utf8)), copyMath(closer: Array("$$".utf8)) { return }
            if isLast { hold() } else { copy(to: index + 1) }
        case UInt8(ascii: "!") where isLast:
            hold()
        case UInt8(ascii: "`"):
            readCodeSpan()
        case UInt8(ascii: "*"), UInt8(ascii: "~"), UInt8(ascii: "_"):
            readStyle()
        case UInt8(ascii: "["):
            let hasImageMark = output.last == UInt8(ascii: "!")
            brackets.append(output.count - (hasImageMark ? 1 : 0)..<output.count + 1)
            copy(to: index + 1)
        case UInt8(ascii: "]"):
            readBracketEnd()
        case UInt8(ascii: "<"):
            // An address in angle brackets. It shows without them, so it waits for its end.
            let end = wordEnd(from: index + 1) { $0 == UInt8(ascii: "<") || $0 == UInt8(ascii: ">") }
            if end == paragraphEnd, canGrow { return hold() }
            copy(to: end < paragraphEnd && input[end] == UInt8(ascii: ">") ? end + 1 : index + 1)
        case UInt8(ascii: "&"):
            // An entity such as `&amp;` shows as one character.
            let end = wordEnd(from: index + 1) { !CodeLanguage.isWord($0) && $0 != UInt8(ascii: "#") }
            if end == paragraphEnd, canGrow, end - index <= 32 { hold() } else { copy(to: index + 1) }
        case UInt8(ascii: ":") where input[index..<paragraphEnd].starts(with: Array("://".utf8)):
            // A `_` in an address is no style. At its end, it can be one.
            var end = wordEnd(from: index + 1) { Self.addressEnds.contains($0) }
            while input[end - 1] == UInt8(ascii: "_") { end -= 1 }
            copy(to: end)
        default:
            var end = index + 1
            while end < lineEnd, !Self.special.contains(input[end]) { end += 1 }
            copy(to: end)
        }
    }

    private static let special = Array("\\$`*_~[]<&:!".utf8)
    private static let addressEnds = Array("*~`)]<\"".utf8)

    private func wordEnd(from start: Int, orAt isEnd: (UInt8) -> Bool) -> Int {
        var end = start
        while end < paragraphEnd, !Self.isSpace(input[end]), !isEnd(input[end]) { end += 1 }
        return end
    }

    private static func isSpace(_ byte: UInt8) -> Bool { MarkdownLine.isSpace(byte) || byte == UInt8(ascii: "\n") }

    /// Not a space and no punctuation, for the style rules. A `_` is punctuation there.
    private static func isLetter(_ byte: UInt8) -> Bool { CodeLanguage.isWord(byte) && byte != UInt8(ascii: "_") }

    /// Does not show the rest of the text, because the next characters decide what it is.
    private mutating func hold() { index = paragraphEnd }

    private mutating func copy(to end: Int) {
        output.append(contentsOf: input[index..<end])
        index = end
    }

    private mutating func find(_ closer: [UInt8], from start: Int) -> Int? {
        guard !missing.contains(closer) else { return nil }
        var position = start
        while position + closer.count <= paragraphEnd {
            if input[position] == closer[0], input[position..<position + closer.count] == closer[...] { return position }
            position += 1
        }
        missing.insert(closer)
        return nil
    }

    private mutating func copyMath(closer: [UInt8]) -> Bool {
        let tick = UInt8(ascii: "`")
        let end = find(closer, from: index + 2)
        guard end != nil || canGrow else { return false }
        var tex = input[index + 2..<(end ?? paragraphEnd)]
        // The first half of the closer.
        if end == nil, tex.last == closer[0] { tex.removeLast() }
        let after = end.map { $0 + 2 } ?? paragraphEnd
        if tex.allSatisfy(Self.isSpace) {
            if end == nil { hold() }
            return end == nil
        }
        guard !tex.contains(tick), output.last != tick, after == input.endIndex || input[after] != tick else { return false }
        output.append(tick)
        output += Self.mathStart
        output += input[index..<index + 2]
        output += tex
        output += closer
        output += Self.mathEnd
        output.append(tick)
        index = after
        return true
    }

    private mutating func readCodeSpan() {
        let tick = UInt8(ascii: "`")
        let run = Array(input[index..<paragraphEnd].prefix { $0 == tick })
        if !missing.contains(run) {
            var position = index + run.count
            while position < paragraphEnd {
                guard input[position] == tick else {
                    position += 1
                    continue
                }
                let count = input[position..<paragraphEnd].prefix { $0 == tick }.count
                position += count
                if count == run.count { return copy(to: position) }
            }
            missing.insert(run)
        }
        guard isStreaming, paragraphEnd == input.endIndex else { return copy(to: index + run.count) }
        // The rest of the text is code that has no end yet.
        let rest = input[index + run.count..<paragraphEnd]
        if !rest.allSatisfy({ MarkdownLine.isSpace($0) || $0 == UInt8(ascii: "\n") }) {
            output += run
            output += rest
            if rest.last == tick { output.append(UInt8(ascii: " ")) }
            output += run
        }
        index = paragraphEnd
    }

    /// Opens and closes styles by the CommonMark rules for the characters on both sides.
    private mutating func readStyle() {
        let character = input[index]
        let count = input[index..<paragraphEnd].prefix { $0 == character }.count
        let end = index + count
        guard canGrow else { return copy(to: end) }
        // The next characters decide if these open or close a style. `closeOpenSpans` closes the open ones.
        if end == paragraphEnd { return hold() }
        let before = index > input.startIndex ? input[index - 1] : UInt8(ascii: " ")
        let after = input[end]
        let isWordBefore = Self.isLetter(before), isWordAfter = Self.isLetter(after)
        let isLeft = !Self.isSpace(after) && (isWordAfter || !isWordBefore)
        let isRight = !Self.isSpace(before) && (isWordBefore || !isWordAfter)
        guard character != UInt8(ascii: "~") || count == 2 else { return copy(to: end) }
        copy(to: end)
        let isInWord = isWordBefore && isWordAfter
        if character == UInt8(ascii: "_"), isInWord { return }
        var rest = count
        if isRight { rest = close(character, count: count, canOpen: isLeft) }
        // "2*3" is much more common than a style that starts in a word.
        if rest > 0, isLeft, !(isInWord && count == 1 && before < 0x80) {
            styles.append(OpenStyle(character: character, count: rest, start: output.count))
        }
    }

    /// - Returns: How many of the characters closed nothing.
    private mutating func close(_ character: UInt8, count: Int, canOpen: Bool) -> Int {
        var rest = count
        while rest > 0, let open = styles.lastIndex(where: { $0.character == character }) {
            let size = styles[open].count
            // The CommonMark rule for `*` in `**f(a*b)**`.
            if canOpen, (size + count) % 3 == 0, size % 3 != 0 { return rest }
            styles.removeSubrange((open + 1)...)
            if size > rest {
                styles[open].count -= rest
                return 0
            }
            rest -= size
            styles.removeLast()
        }
        return rest
    }

    private mutating func readBracketEnd() {
        let end = index + 1
        if end == paragraphEnd {
            if canGrow, !brackets.isEmpty { hold() } else { copy(to: end) }
            return
        }
        if input[end] == UInt8(ascii: ":") {
            copy(to: end)
            output += Self.definitionMark
        } else if input[end] == UInt8(ascii: "("), let close = addressEnd(from: end) {
            copy(to: close + 1)
        } else if input[end] == UInt8(ascii: "("), canGrow, !brackets.isEmpty {
            // The label is complete and the address is not.
            return hold()
        } else {
            copy(to: end)
        }
        _ = brackets.popLast()
    }

    /// The `)` that belongs to the `(` at `start`. An address over the limits is no link: 2048 bytes, and 32
    /// brackets one in the other, as in CommonMark.
    private func addressEnd(from start: Int) -> Int? {
        var depth = 0
        var position = start
        while position < min(paragraphEnd, start + 2048) {
            switch input[position] {
            case UInt8(ascii: "\\"): position += 1
            case UInt8(ascii: "("):
                depth += 1
                if depth > 32 { return nil }
            case UInt8(ascii: ")"):
                depth -= 1
                if depth == 0 { return position }
            default: break
            }
            position += 1
        }
        return nil
    }

    private mutating func closeOpenSpans() {
        removeOpenBrackets()
        for style in styles.reversed() {
            while let last = output.last, Self.isSpace(last) { output.removeLast() }
            if output.count <= style.start {
                // The style has no text yet.
                output.removeSubrange((style.start - style.count)...)
            } else {
                output.append(contentsOf: repeatElement(style.character, count: style.count))
            }
        }
    }

    private mutating func removeOpenBrackets() {
        guard !brackets.isEmpty else { return }
        var kept: [UInt8] = []
        var start = 0
        var style = 0
        for bracket in brackets {
            while style < styles.count, styles[style].start <= bracket.lowerBound {
                styles[style].start -= start - kept.count
                style += 1
            }
            kept += output[start..<bracket.lowerBound]
            start = bracket.upperBound
            // Without a mark, "1. " of "[1. a" starts a list. Before a style, the mark would be a letter.
            if start < output.count, !Array("*_~".utf8).contains(output[start]) { kept += Self.definitionMark }
        }
        kept += output[start...]
        for index in style..<styles.count { styles[index].start -= output.count - kept.count }
        output = kept
    }
}
