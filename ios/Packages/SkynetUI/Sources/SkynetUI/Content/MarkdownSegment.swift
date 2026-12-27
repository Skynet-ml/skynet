/// The text of one or a few top-level blocks. It never continues a block of the segment before it.
struct MarkdownSegment: Sendable {
    enum Kind: Equatable, Sendable {
        case text, indentedCode, quote
        case listItem(MarkdownLine.ListMarker)
        case fence(MarkdownLine.Fence)
        case math(closer: [UInt8])
    }

    enum Step {
        case open
        /// The line is the end of the segment.
        case ended
        /// The line is not in this segment.
        case startsNext
        /// The segment is too large, or a long line goes on. The line is not in it.
        case needsCut(CutPlace)
    }

    enum CutPlace {
        case best, end, inLine
    }

    let kind: Kind
    /// The number of an ordered item when it is not the written one.
    var number: Int?
    let start: Int
    private let limits: MarkdownLimits
    /// What this segment opens again, and the size of the lines that do it.
    private var continuation: MarkdownContinuation?
    private var prelude = 0
    private var bytes: [UInt8] = []
    private var code = CodeText(language: "")
    private var lastLine = 0
    private var endsWithBlank = false
    /// A line has not the mark of the quote or the columns of the item. It can be a paragraph after them.
    private var hasLooseLine = false
    /// The columns before the last line that is not blank.
    private var lastIndent = 0
    /// Only cmark knows if a line such as "2. b" is text or an item.
    private var hasPossibleItem = false
    /// The last line was cut, so the next one is no new line.
    private var isInLongLine = false
    /// The last line ends the block: a heading, a rule or a formula on one line.
    private var isClosed = false
    private var tableLines: Int?

    init(_ line: MarkdownLine, at start: Int, hasLineEnd: Bool, limits: MarkdownLimits) {
        self.start = start
        self.limits = limits
        if line.indent < 4, line.nesting > MarkdownDocument.mostNesting {
            kind = .text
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
            appendLine(line, hasLineEnd: hasLineEnd)
        }
    }

    /// A segment that goes on where another one was cut.
    init(_ continuation: MarkdownContinuation, isInLine: Bool, at start: Int, limits: MarkdownLimits) {
        self.start = start
        self.limits = limits
        self.continuation = continuation
        kind = switch continuation.containers.first {
        case .quote: .quote
        case .item(let width, let delimiter, let number):
            .listItem(.init(delimiter: delimiter, number: number, contentColumn: width, isEmpty: false))
        case nil: if case .indentedCode? = continuation.leaf { .indentedCode } else { .text }
        }
        bytes = continuation.prelude(isInLine: isInLine)
        prelude = bytes.count
        lastLine = bytes.lastIndex(of: UInt8(ascii: "\n")).map { $0 + 1 } ?? 0
        isInLongLine = isInLine
        switch continuation.leaf {
        case .table: tableLines = 0
        case .heading: isClosed = kind == .text
        case nil: endsWithBlank = kind != .quote
        default: break
        }
    }

    // MARK: Lines

    mutating func add(_ line: MarkdownLine, hasLineEnd: Bool) -> Step {
        let continuesLine = isInLongLine
        isInLongLine = !hasLineEnd
        switch kind {
        case .fence(let fence):
            if !continuesLine, line.closes(fence) { return .ended }
            let indent = continuesLine ? 0 : line.bytes.prefix(fence.indent).prefix { $0 == UInt8(ascii: " ") }.count
            code.append(String(decoding: line.bytes.dropFirst(indent), as: UTF8.self) + (hasLineEnd ? "\n" : ""))
            return .open
        case .math(let closer):
            // TeX has no blank line in a formula. Without a closer, the rest of the message stays text.
            if line.isBlank { return .ended }
            if isClosed { return .startsNext }
            guard line.content.count >= 2, line.content.suffix(2) == closer[...] else {
                appendMath(line.bytes, hasLineEnd: hasLineEnd)
                return .open
            }
            appendMath(line.bytes[..<(line.content.endIndex - 2)], hasLineEnd: false)
            return .ended
        default:
            if continuesLine {
                if line.bytes.isEmpty {
                    appendRest([], hasLineEnd: hasLineEnd)
                    return .open
                }
                return .needsCut(.inLine)
            }
            if line.isBlank {
                if hasPossibleItem { return .needsCut(.end) }
                // Indented code can go on after a blank line.
                if isEmptyItem || (kind == .quote || kind == .text) && lastIndent < 4 { return .ended }
            } else if hasLooseLine, isLooseBlock(line) {
                return .needsCut(.end)
            } else if isClosed || startsNext(line) {
                return hasPossibleItem ? .needsCut(.end) : .startsNext
            }
            if isFull(with: line) { return .needsCut(.best) }
            appendLine(line, hasLineEnd: hasLineEnd)
            return .open
        }
    }

    private mutating func appendMath(_ tex: ArraySlice<UInt8>, hasLineEnd: Bool) {
        guard !tex.isEmpty else { return }
        code.append(String(decoding: tex, as: UTF8.self) + (hasLineEnd ? "\n" : ""))
    }

    mutating func appendLine(_ line: MarkdownLine, hasLineEnd: Bool) {
        let isFirst = bytes.isEmpty
        lastLine = bytes.count
        bytes += harmless(line)
        if hasLineEnd { bytes.append(UInt8(ascii: "\n")) }
        isInLongLine = !hasLineEnd
        endsWithBlank = line.isBlank
        if !line.isBlank { lastIndent = line.indent }
        if !isFirst, !line.isBlank, isLoose(line) { hasLooseLine = true }
        if !isFirst, hasOpenText, line.listMarker != nil { hasPossibleItem = true }
        isClosed = kind == .text && line.indent < 4 && (line.isRule || isFirst && line.isHeading)
        if line.isBlank {
            tableLines = nil
        } else if let count = tableLines {
            tableLines = count + 1
        } else if !isFirst, line.tableRulePipes != nil {
            tableLines = 0
        }
    }

    private func isLoose(_ line: MarkdownLine) -> Bool {
        switch kind {
        case .quote: !line.isQuote
        case .listItem(let marker): line.indent < marker.contentColumn
        default: false
        }
    }

    /// The line starts a block that has the columns of the item, but the item can have its end before it.
    private func isLooseBlock(_ line: MarkdownLine) -> Bool {
        line.indent < 4 && !isLoose(line) && (line.listMarker != nil || startsBlock(line))
    }

    /// An item without text ends at a blank line below it.
    private var isEmptyItem: Bool {
        if case .listItem(let marker) = kind { marker.isEmpty && lastLine == 0 } else { false }
    }

    /// Adds the rest of a line that was cut.
    mutating func appendRest(_ rest: ArraySlice<UInt8>, hasLineEnd: Bool) {
        bytes += rest
        if hasLineEnd { bytes.append(UInt8(ascii: "\n")) }
        isInLongLine = !hasLineEnd
    }

    /// The line with a mark, when cmark would make too many quotes, items or columns of it. So it stays text.
    private func harmless(_ line: MarkdownLine) -> ArraySlice<UInt8> {
        var place = line.content.startIndex
        if line.nesting <= MarkdownDocument.mostNesting {
            guard let pipes = line.tableRulePipes, pipes > MarkdownDocument.mostTableColumns else { return line.bytes }
            place = line.content.firstIndex { !MarkdownLine.isSpace($0) && $0 != UInt8(ascii: ">") } ?? place
        }
        return line.bytes[..<place] + MarkdownSource.definitionMark + line.bytes[place...]
    }

    /// Cuts the segment. It keeps the first part.
    ///
    /// - Returns: The text after the cut and what is open there; `nil` when there is no place for a cut.
    mutating func cut(_ place: CutPlace) -> (rest: ArraySlice<UInt8>, continuation: MarkdownContinuation)? {
        let isLarge = bytes.count - prelude > limits.segmentBytes / 2
        guard place != .best || lastLine > prelude, let cut = MarkdownParser.cut(
            bytes, prelude: prelude, continuation: continuation, firstNumber: number,
            place: place, onlyTable: place == .best && !isLarge, limits: limits
        ) else {
            // The lines were no table.
            tableLines = nil
            return nil
        }
        let rest = bytes[cut.offset...]
        bytes.removeSubrange(cut.offset...)
        lastLine = 0
        return (rest, cut.continuation)
    }

    /// The size of the text, without the lines that this segment added.
    var size: Int { bytes.count - prelude }

    private func isFull(with line: MarkdownLine) -> Bool {
        size + line.bytes.count > limits.segmentBytes || (tableLines ?? 0) >= limits.tableLines
    }

    private func startsNext(_ line: MarkdownLine) -> Bool {
        switch kind {
        case .listItem(let marker):
            if line.indent >= marker.contentColumn { return false }
            if endsWithBlank { return true }
            return line.indent < 4 && (startsItem(line) || startsBlock(line))
        case .indentedCode:
            return line.indent < 4
        default:
            guard line.indent < 4 else { return false }
            return endsWithBlank || startsBlock(line) || startsItem(line)
        }
    }

    /// Whether the line can be in a paragraph of this segment that has no container.
    private var hasOpenText: Bool { kind == .text || hasLooseLine }

    private func startsItem(_ line: MarkdownLine) -> Bool {
        guard let marker = line.listMarker else { return false }
        // In a paragraph, "2." is text and "-" makes a title.
        return !hasOpenText || !marker.isEmpty && (marker.number ?? 1) == 1
    }

    private func startsBlock(_ line: MarkdownLine) -> Bool {
        // "---" below a paragraph makes it a title.
        let isRule = line.isRule && !(hasOpenText && line.content.first == UInt8(ascii: "-"))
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
        default:
            var text = bytes[...]
            // The header of a table looks like a paragraph until the line below it is there.
            if isStreaming, tableLines == nil, lastLine >= prelude, startsTable(bytes[lastLine...]) {
                text = bytes[..<lastLine]
            }
            contents = MarkdownParser.contents(
                of: text, firstNumber: number, continuation: continuation, isStreaming: isStreaming
            )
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
