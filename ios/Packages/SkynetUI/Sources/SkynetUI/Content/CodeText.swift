/// The text of a code block, in chunks. The end of a long block can thus grow without
/// a copy of its start, and a view can draw only the chunks on the screen.
public struct CodeText: Equatable, Sendable {
    static let chunkBytes = 4096
    /// A line this long does not fit in one chunk.
    static let longestChunkBytes = 32 * 1024
    /// A longer line is cut, here and in `MarkdownDocument`. A minified file can be one line of a megabyte.
    static let lineBytes = 16 * 1024
    /// More text at one time makes the scroll slow.
    static let partBytes = 64 * 1024

    /// The first word after the fence, as written; empty for no language.
    /// The view shows a language that it does not know, such as `mermaid`, without colors.
    public let language: String
    public let isMath: Bool
    /// Each chunk other than the last ends at a line end, if its lines are not too long.
    public private(set) var chunks: [String] = []

    public var text: String { chunks.joined() }

    init(language: String, isMath: Bool = false) {
        self.language = language
        self.isMath = isMath
    }

    /// - Parameter language: A name such as `swift`, or the end of a file name. An unknown one gives no colors.
    public init(language: String, text: String) {
        self.init(language: language)
        var rest = text.utf8[...]
        while !rest.isEmpty {
            // Little more than one part, because each part of a long line would search the rest of it again.
            // The bytes after the limit show where the character at the limit ends.
            let start = rest.prefix(Self.lineBytes + 256)
            let lineEnd = start.firstIndex(of: UInt8(ascii: "\n")).map(start.index(after:)) ?? start.endIndex
            let end = Self.cut(start[..<lineEnd])
            append(String(decoding: rest[..<end], as: UTF8.self))
            rest = rest[end...]
        }
        self = withoutLastLineEnd
    }

    /// - Parameter line: One line with its line end, or a part of a long line.
    mutating func append(_ line: String) {
        guard !line.isEmpty else { return }
        if let last = chunks.last {
            let size = last.utf8.count
            let isFull = size >= Self.chunkBytes && last.utf8.last == UInt8(ascii: "\n")
            if !isFull, size < Self.longestChunkBytes {
                chunks[chunks.count - 1] += line
                return
            }
        }
        chunks.append(line)
    }

    /// The end of the part of `line` that goes into one append. It cuts no character, such as a letter with
    /// its accents, when that is possible.
    private static func cut(_ line: Substring.UTF8View) -> String.Index {
        guard line.count > lineBytes else { return line.endIndex }
        var place = line.index(line.startIndex, offsetBy: lineBytes)
        // Between two ASCII bytes there is always an end of a character, but not inside of a CR LF.
        for _ in 0..<256 {
            let before = line.index(before: place)
            let isLineEnd = line[before] == UInt8(ascii: "\r") && line[place] == UInt8(ascii: "\n")
            if line[before] < 0x80, line[place] < 0x80, !isLineEnd { return place }
            place = before
        }
        place = line.startIndex
        for character in Substring(line) {
            let next = line.index(place, offsetBy: character.utf8.count)
            if line.distance(from: line.startIndex, to: next) > lineBytes { break }
            place = next
        }
        if place > line.startIndex { return place }
        // One character is larger than the limit. The cut goes between two of its code points.
        place = line.index(line.startIndex, offsetBy: lineBytes)
        while line[place] & 0xC0 == 0x80 { place = line.index(before: place) }
        return place
    }

    /// How many chunks a view shows after it opened `parts` parts of about `partBytes`.
    func chunkCount(parts: Int) -> Int {
        var (left, size) = (parts, 0)
        for (index, chunk) in chunks.enumerated() {
            size += chunk.utf8.count
            guard size >= Self.partBytes else { continue }
            (left, size) = (left - 1, 0)
            if left == 0 { return index + 1 }
        }
        return chunks.count
    }

    /// The last line end belongs to the closing fence.
    var withoutLastLineEnd: CodeText {
        guard chunks.last?.utf8.last == UInt8(ascii: "\n") else { return self }
        return without(last: UInt8(ascii: "\n")).without(last: UInt8(ascii: "\r"))
    }

    func without(last byte: UInt8) -> CodeText {
        guard let last = chunks.last, last.utf8.last == byte else { return self }
        var copy = self
        let text = String(decoding: last.utf8.dropLast(), as: UTF8.self)
        if text.isEmpty { copy.chunks.removeLast() } else { copy.chunks[chunks.count - 1] = text }
        return copy
    }
}
