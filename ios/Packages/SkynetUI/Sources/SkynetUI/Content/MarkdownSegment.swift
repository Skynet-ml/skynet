/// The text of one or a few top-level blocks. It never continues a block of the segment before it.
struct MarkdownSegment: Sendable {
    enum Kind: Equatable, Sendable {
        case text, indentedCode, quote
        case listItem(MarkdownLine.ListMarker)
        case fence(MarkdownLine.Fence)
        case math(closer: [UInt8])
        /// Shown as it is, because the parser would nest too deep.
        case plain
    }

    enum Step {
        case open
        /// The line is the end of the segment.
        case ended
        /// The line is not in this segment. The head goes to the next one, when this one is a table.
        case startsNext(tableHead: [UInt8]?)
    }

    let kind: Kind
    /// The number of an ordered item when it is not the written one.
    var number: Int?
    private let start: Int
    private var bytes: [UInt8] = []
    private var code = CodeText(language: "")
    private var lastLine = 0
    private var endsWithBlank = false
    /// The last line was cut, so the next one is no new line.
    private var isInLongLine = false
    /// The last line ends the block: a heading, a rule or a formula on one line.
    private var isClosed = false
    private var tableHead: [UInt8]?
    private var tableLines: Int?

    init(_ line: MarkdownLine, tableHead: [UInt8]?, at start: Int, hasLineEnd: Bool) {
        self.start = start
        if tableHead != nil {
            kind = .text
        } else if line.nesting > MarkdownDocument.mostNesting {
            kind = .plain
        } else if line.indent >= 4 {
            kind = .indentedCode
        } else if let fence = line.fence {
            kind = .fence(fence)
        } else if let closer = line.mathCloser {
            kind = .math(closer: closer)
        } else if line.isQuote {
            kind = .quote
        } else if let marker = line.listMarker {
            kind = .listItem(marker)
        } else {
            kind = .text
        }

        switch kind {
        case .fence(let fence):
            code = CodeText(language: fence.language)
            isInLongLine = !hasLineEnd
        case .math(let closer):
            code = CodeText(language: "latex", isMath: true)
            var tex = line.content.dropFirst(2)
            if tex.count >= 2, tex.suffix(2) == closer[...] {
                tex = tex.dropLast(2)
                isClosed = true
            }
            appendMath(tex, hasLineEnd: hasLineEnd)
        default:
            if let tableHead {
                bytes = tableHead
                self.tableHead = tableHead
                tableLines = 0
            }
            appendLine(line, hasLineEnd: hasLineEnd)
        }
    }

    // MARK: Lines

    mutating func add(_ line: MarkdownLine, hasLineEnd: Bool) -> Step {
        let continuesLine = isInLongLine
        isInLongLine = !hasLineEnd
        switch kind {
        case .plain:
            return .startsNext(tableHead: nil)
        case .fence(let fence):
            if !continuesLine, line.closes(fence) { return .ended }
            let indent = continuesLine ? 0 : line.bytes.prefix(fence.indent).prefix { $0 == UInt8(ascii: " ") }.count
            code.append(String(decoding: line.bytes.dropFirst(indent), as: UTF8.self) + (hasLineEnd ? "\n" : ""))
            return .open
        case .math(let closer):
            // TeX has no blank line in a formula. Without a closer, the rest of the message stays text.
            if line.isBlank { return .ended }
            if isClosed { return .startsNext(tableHead: nil) }
            guard line.content.count >= 2, line.content.suffix(2) == closer[...] else {
                appendMath(line.bytes, hasLineEnd: hasLineEnd)
                return .open
            }
            appendMath(line.bytes[..<(line.content.endIndex - 2)], hasLineEnd: false)
            return .ended
        default:
            if line.isBlank { return addBlank(line) }
            if isFull(with: line) { return .startsNext(tableHead: tableLines == nil ? nil : tableHead) }
            if isClosed || continuesLine || startsNext(line) { return .startsNext(tableHead: nil) }
            appendLine(line, hasLineEnd: hasLineEnd)
            return .open
        }
    }

    private mutating func appendMath(_ tex: ArraySlice<UInt8>, hasLineEnd: Bool) {
        guard !tex.isEmpty else { return }
        code.append(String(decoding: tex, as: UTF8.self) + (hasLineEnd ? "\n" : ""))
    }

    private mutating func addBlank(_ line: MarkdownLine) -> Step {
        switch kind {
        case .listItem, .indentedCode:
            guard bytes.count + line.bytes.count < MarkdownDocument.longestSegmentBytes else { return .ended }
            appendLine(line, hasLineEnd: true)
            endsWithBlank = true
            tableLines = nil
            return .open
        default:
            return .ended
        }
    }

    private mutating func appendLine(_ line: MarkdownLine, hasLineEnd: Bool) {
        let previousLine = lastLine
        let isFirst = bytes.isEmpty
        lastLine = bytes.count
        bytes.append(contentsOf: line.bytes)
        if hasLineEnd { bytes.append(UInt8(ascii: "\n")) }
        endsWithBlank = false
        isInLongLine = !hasLineEnd
        isClosed = kind == .text && (line.isRule || isFirst && line.isHeading)
        if let count = tableLines {
            tableLines = count + 1
        } else if !isFirst, line.tableRulePipes != nil {
            tableLines = 0
            // A large header would make each part of the table large.
            if kind == .text, bytes.count - previousLine <= 1024 { tableHead = Array(bytes[previousLine...]) }
        }
    }

    private func isFull(with line: MarkdownLine) -> Bool {
        bytes.count + line.bytes.count > MarkdownDocument.longestSegmentBytes
            || (tableLines ?? 0) >= MarkdownDocument.mostTableLines
    }

    private func startsNext(_ line: MarkdownLine) -> Bool {
        if let pipes = line.tableRulePipes, pipes > MarkdownDocument.mostTableColumns { return true }
        if line.nesting > MarkdownDocument.mostNesting { return true }

        switch kind {
        case .listItem(let marker):
            if line.indent >= marker.contentColumn { return false }
            if endsWithBlank { return true }
            return line.indent < 4 && (line.listMarker != nil || startsBlock(line))
        case .indentedCode:
            return line.indent < 4
        default:
            guard line.indent < 4 else { return false }
            if startsBlock(line) { return true }
            // In a paragraph, "2." is text and not the start of a list.
            guard let marker = line.listMarker else { return false }
            return kind == .quote || !marker.isEmpty && (marker.number ?? 1) == 1
        }
    }

    private func startsBlock(_ line: MarkdownLine) -> Bool {
        // "---" below a paragraph makes it a title.
        let isRule = line.isRule && !(kind == .text && line.content.first == UInt8(ascii: "-"))
        return line.isHeading || isRule || line.fence != nil || line.mathCloser != nil || (line.isQuote && kind != .quote)
    }

    // MARK: Blocks

    /// Whether the start of a line does not show yet, because the next characters decide what it is.
    func hides(_ line: MarkdownLine) -> Bool {
        if isInLongLine { return false }
        switch kind {
        case .fence(let fence):
            return line.content.count < fence.count && line.content.allSatisfy { $0 == fence.character }
        case .math(let closer):
            return line.content.count == 1 && line.content.first == closer[0]
        default:
            return line.isOnlyMarkers
        }
    }

    func appendBlocks(to blocks: inout [MarkdownBlock], isStreaming: Bool) {
        let contents: [MarkdownBlock.Content]
        switch kind {
        case .fence:
            contents = [.code(code.withoutLastLineEnd)]
        case .math(let closer):
            // The first half of the closer does not show.
            contents = [.code((isStreaming && !isClosed ? code.without(last: closer[0]) : code).withoutLastLineEnd)]
        case .plain:
            var text = InlineText()
            text.append(String(decoding: MarkdownLine(bytes[...]).content, as: UTF8.self), style: [], link: nil)
            contents = [.paragraph(text)]
        default:
            var text = bytes[...]
            // The header of a table looks like a paragraph until the line below it is there.
            if isStreaming, tableLines == nil, startsTable(bytes[lastLine...]) {
                text = bytes[..<lastLine]
            }
            contents = MarkdownParser.contents(of: text, firstNumber: number, isStreaming: isStreaming)
        }
        // A segment has fewer blocks than bytes, so an id is never used two times.
        for (index, content) in contents.enumerated() {
            blocks.append(MarkdownBlock(id: start + index, content: content))
        }
    }

    private func startsTable(_ bytes: ArraySlice<UInt8>) -> Bool {
        var line = MarkdownLine(bytes.prefix { $0 != UInt8(ascii: "\n") })
        while line.isQuote || line.listMarker?.isEmpty == false {
            line = MarkdownLine(line.content.drop { !MarkdownLine.isSpace($0) && $0 != UInt8(ascii: ">") }.dropFirst())
        }
        return line.content.first == UInt8(ascii: "|")
    }
}
