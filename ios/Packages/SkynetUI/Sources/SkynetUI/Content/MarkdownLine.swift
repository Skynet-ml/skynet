/// What the start of one line says about the block structure.
struct MarkdownLine {
    struct ListMarker: Equatable {
        /// `-`, `*`, `+`, `.` or `)`. Another one starts another list.
        let delimiter: UInt8
        let number: Int?
        /// The column where the text of the item starts.
        let contentColumn: Int
        let isEmpty: Bool
    }

    struct Fence: Equatable {
        let character: UInt8
        let count: Int
        let indent: Int
        let language: String
    }

    let bytes: ArraySlice<UInt8>
    /// Columns before the first character; a tab goes to the next multiple of 4.
    let indent: Int
    /// The line without the spaces at both ends.
    let content: ArraySlice<UInt8>

    var isBlank: Bool { content.isEmpty }

    init(_ bytes: ArraySlice<UInt8>) {
        self.bytes = bytes
        var column = 0
        var start = bytes.startIndex
        while start < bytes.endIndex, Self.isSpace(bytes[start]) {
            column += bytes[start] == Self.tab ? 4 - column % 4 : 1
            start += 1
        }
        var end = bytes.endIndex
        while end > start, Self.isSpace(bytes[end - 1]) { end -= 1 }
        indent = column
        content = bytes[start..<end]
    }

    static let tab = UInt8(ascii: "\t")
    static func isSpace(_ byte: UInt8) -> Bool { byte == UInt8(ascii: " ") || byte == tab }

    var isHeading: Bool {
        let level = content.prefix { $0 == UInt8(ascii: "#") }.count
        return (1...6).contains(level) && (content.count == level || Self.isSpace(content[content.startIndex + level]))
    }

    var isRule: Bool {
        guard let first = content.first, first == UInt8(ascii: "-") || first == UInt8(ascii: "*")
            || first == UInt8(ascii: "_") else { return false }
        var count = 0
        for byte in content {
            if byte == first { count += 1 } else if !Self.isSpace(byte) { return false }
        }
        return count >= 3
    }

    var isQuote: Bool { content.first == UInt8(ascii: ">") }

    var fence: Fence? {
        guard let first = content.first, first == UInt8(ascii: "`") || first == UInt8(ascii: "~") else { return nil }
        let count = content.prefix { $0 == first }.count
        let info = content.dropFirst(count)
        guard count >= 3, first == UInt8(ascii: "~") || !info.contains(first) else { return nil }
        let word = info.drop(while: Self.isSpace).prefix { !Self.isSpace($0) }
        return Fence(character: first, count: count, indent: indent, language: String(decoding: word, as: UTF8.self))
    }

    func closes(_ fence: Fence) -> Bool {
        indent < 4 && content.count >= fence.count && content.allSatisfy { $0 == fence.character }
    }

    /// The end mark of a formula that starts here on its own lines: `$$` or `\]`.
    var mathCloser: [UInt8]? {
        let closer: [UInt8]
        if content.starts(with: Array("$$".utf8)) {
            closer = Array("$$".utf8)
        } else if content.starts(with: Array("\\[".utf8)) {
            closer = Array("\\]".utf8)
        } else {
            return nil
        }
        // Text after the formula makes it a part of a paragraph.
        let rest = content.dropFirst(2)
        guard let end = rest.firstRange(of: closer) else { return closer }
        return end.upperBound == rest.endIndex ? closer : nil
    }

    var listMarker: ListMarker? {
        guard let first = content.first, !isRule else { return nil }
        var width = 1
        var number: Int?
        var delimiter = first
        if (UInt8(ascii: "0")...UInt8(ascii: "9")).contains(first) {
            let digits = content.prefix(10).prefix { (UInt8(ascii: "0")...UInt8(ascii: "9")).contains($0) }
            // CommonMark allows 9 digits.
            guard digits.count < 10, let end = content.dropFirst(digits.count).first,
                  end == UInt8(ascii: ".") || end == UInt8(ascii: ")") else { return nil }
            number = digits.reduce(0) { $0 * 10 + Int($1 - UInt8(ascii: "0")) }
            delimiter = end
            width = digits.count + 1
        } else if ![UInt8(ascii: "-"), UInt8(ascii: "*"), UInt8(ascii: "+")].contains(first) {
            return nil
        }
        let markerEnd = indent + width
        let rest = content.dropFirst(width)
        if rest.isEmpty {
            return ListMarker(delimiter: delimiter, number: number, contentColumn: markerEnd + 1, isEmpty: true)
        }
        guard Self.isSpace(rest[rest.startIndex]) else { return nil }
        var column = markerEnd
        for byte in rest.prefix(while: Self.isSpace) { column += byte == Self.tab ? 4 - column % 4 : 1 }
        // More than 4 spaces are the start of indented code in the item.
        if column - markerEnd > 4 { column = markerEnd + 1 }
        return ListMarker(delimiter: delimiter, number: number, contentColumn: column, isEmpty: false)
    }

    /// How many quotes and lists this line opens one in the other.
    var nesting: Int {
        var count = 0
        var rest = content
        while let first = rest.first {
            if first == UInt8(ascii: ">") {
                rest = rest.dropFirst()
            } else if [UInt8(ascii: "-"), UInt8(ascii: "*"), UInt8(ascii: "+")].contains(first) {
                guard let next = rest.dropFirst().first, Self.isSpace(next) else { break }
                rest = rest.dropFirst()
            } else {
                let digits = rest.prefix(10).prefix { (UInt8(ascii: "0")...UInt8(ascii: "9")).contains($0) }
                let end = rest.dropFirst(digits.count)
                guard !digits.isEmpty, let mark = end.first, mark == UInt8(ascii: ".") || mark == UInt8(ascii: ")"),
                      let next = end.dropFirst().first, Self.isSpace(next) else { break }
                rest = end.dropFirst()
            }
            count += 1
            rest = rest.drop(while: Self.isSpace)
        }
        return count
    }

    /// The number of `|` in the line below a table header; `nil` for another line.
    var tableRulePipes: Int? {
        var pipes = 0
        var hasDash = false
        for byte in content {
            switch byte {
            case UInt8(ascii: "|"): pipes += 1
            case UInt8(ascii: "-"): hasDash = true
            case UInt8(ascii: ":"), UInt8(ascii: ">"), UInt8(ascii: " "), Self.tab: break
            default: return nil
            }
        }
        return hasDash && pipes > 0 ? pipes : nil
    }

    /// The line can still become a list, a task, a heading, a fence, a rule or a table. While it streams, it is not shown.
    var isOnlyMarkers: Bool {
        var previous: UInt8 = 0
        return content.allSatisfy { byte in
            defer { previous = byte }
            switch byte {
            case UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: " "), Self.tab: return true
            case UInt8(ascii: "x"), UInt8(ascii: "X"): return previous == UInt8(ascii: "[")
            default: return Self.markers.contains(byte)
            }
        }
    }

    private static let markers = Set("-=*+_#>`~|:.)$\\[]!".utf8)
}
