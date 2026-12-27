/// The text that goes to cmark, with marks for what cmark does not know.
///
/// - A formula becomes a code span, so that cmark does not read its `\` and `_`.
/// - `]:` gets a mark, so that `[label]: url` stays text.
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
        let count: Int
    }

    private var styles: [OpenStyle] = []
    private var bracket: Range<Int>?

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
        bracket = nil
        missing = []
    }

    private mutating func startParagraph() {
        var end = index
        while end < input.endIndex {
            let next = input[end...].firstIndex(of: UInt8(ascii: "\n")).map { $0 + 1 } ?? input.endIndex
            let line = MarkdownLine(input[end..<next].prefix { $0 != UInt8(ascii: "\n") })
            if end > index, line.isBlank || line.fence != nil { break }
            end = next
        }
        endParagraph(at: end)
    }

    private mutating func readInline(lineEnd: Int) {
        switch input[index] {
        case UInt8(ascii: "\\"):
            let next = index + 1 < paragraphEnd ? input[index + 1] : 0
            if next == UInt8(ascii: "("), copyMath(closer: Array("\\)".utf8)) { return }
            if next == UInt8(ascii: "["), copyMath(closer: Array("\\]".utf8)) { return }
            copy(to: min(index + 2, paragraphEnd))
        case UInt8(ascii: "$"):
            if input[index..<paragraphEnd].starts(with: Array("$$".utf8)), copyMath(closer: Array("$$".utf8)) { return }
            copy(to: index + 1)
        case UInt8(ascii: "`"):
            readCodeSpan()
        case UInt8(ascii: "*"), UInt8(ascii: "~"):
            readStyle()
        case UInt8(ascii: "["):
            let hasImageMark = output.last == UInt8(ascii: "!")
            bracket = output.count - (hasImageMark ? 1 : 0)..<output.count + 1
            copy(to: index + 1)
        case UInt8(ascii: "]"):
            readBracketEnd()
        default:
            var end = index + 1
            while end < lineEnd, !Self.special.contains(input[end]) { end += 1 }
            copy(to: end)
        }
    }

    private static let special = Array("\\$`*~[]".utf8)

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
        guard let end = find(closer, from: index + 2) else { return false }
        let formula = input[index..<end + 2]
        let tex = formula.dropFirst(2).dropLast(2)
        let tick = UInt8(ascii: "`")
        guard !tex.allSatisfy({ MarkdownLine.isSpace($0) || $0 == UInt8(ascii: "\n") }), !tex.contains(tick),
              output.last != tick, end + 2 == input.endIndex || input[end + 2] != tick else { return false }
        output.append(tick)
        output += Self.mathStart
        output += formula
        output += Self.mathEnd
        output.append(tick)
        index = end + 2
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

    private mutating func readStyle() {
        let character = input[index]
        let count = input[index..<paragraphEnd].prefix { $0 == character }.count
        let end = index + count
        guard isStreaming, paragraphEnd == input.endIndex, count <= 3, character == UInt8(ascii: "*") || count == 2 else {
            return copy(to: end)
        }
        let isSpaceBefore = output.last.map { MarkdownLine.isSpace($0) || $0 == UInt8(ascii: "\n") } ?? true
        let isSpaceAfter = end == paragraphEnd || MarkdownLine.isSpace(input[end]) || input[end] == UInt8(ascii: "\n")
        if !isSpaceBefore, let open = styles.last, open.character == character {
            if open.count <= count {
                styles.removeLast()
            } else if end == paragraphEnd {
                // One half of the closer is here.
                index = end
                return
            }
        } else if !isSpaceAfter {
            styles.append(OpenStyle(character: character, count: count))
        } else if end == paragraphEnd {
            // The text of this style is not here yet.
            index = end
            return
        }
        copy(to: end)
    }

    private mutating func readBracketEnd() {
        let end = index + 1
        guard end < paragraphEnd else { return copy(to: end) }
        if input[end] == UInt8(ascii: ":") {
            copy(to: end)
            output += Self.definitionMark
        } else if input[end] == UInt8(ascii: "(") {
            if let close = find([UInt8(ascii: ")")], from: end) {
                copy(to: close + 1)
            } else if isStreaming, paragraphEnd == input.endIndex, bracket != nil {
                // The label is complete and the address is not.
                index = paragraphEnd
                return
            } else {
                copy(to: end)
            }
        } else {
            copy(to: end)
        }
        bracket = nil
    }

    private mutating func closeOpenSpans() {
        if let bracket { output.removeSubrange(bracket) }
        guard !styles.isEmpty else { return }
        while let last = output.last, MarkdownLine.isSpace(last) || last == UInt8(ascii: "\n") { output.removeLast() }
        for style in styles.reversed() {
            output.append(contentsOf: repeatElement(style.character, count: style.count))
        }
    }
}
