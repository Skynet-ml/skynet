/// The text of a code block, in chunks. The end of a long block can thus grow without
/// a copy of its start, and a view can draw only the chunks on the screen.
public struct CodeText: Equatable, Sendable {
    static let chunkBytes = 4096
    /// A line this long does not fit in one chunk.
    static let longestChunkBytes = 32 * 1024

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
            let end = rest.firstIndex(of: UInt8(ascii: "\n")).map(rest.index(after:)) ?? rest.endIndex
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

    /// The last line end belongs to the closing fence.
    var withoutLastLineEnd: CodeText { without(last: UInt8(ascii: "\n")) }

    func without(last byte: UInt8) -> CodeText {
        guard let last = chunks.last, last.utf8.last == byte else { return self }
        var copy = self
        let text = String(decoding: last.utf8.dropLast(), as: UTF8.self)
        if text.isEmpty { copy.chunks.removeLast() } else { copy.chunks[chunks.count - 1] = text }
        return copy
    }
}
