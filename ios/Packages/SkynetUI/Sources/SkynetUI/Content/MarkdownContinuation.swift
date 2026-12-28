import cmark_gfm
import cmark_gfm_extensions

/// How large the parts are that the document parses again. The tests use small ones.
struct MarkdownLimits: Sendable {
    /// A longer line is cut. It keeps one line without an end inside the limits.
    var lineBytes = CodeText.lineBytes
    var segmentBytes = 32 * 1024
    var tableLines = 200
    /// A larger header does not show again in the next part of its table.
    var headerBytes = 1024
}

/// What is open where a segment is cut: the quotes and items, and the block in them.
///
/// The next segment starts with lines that open the same again. So a cut never changes how
/// cmark reads the text after it.
struct MarkdownContinuation: Sendable {
    enum Container: Sendable {
        case quote
        /// - width: The columns before the text of the item.
        /// - number: The number of the item, and `nil` for a bullet.
        case item(width: Int, delimiter: UInt8, number: Int?)
    }

    enum Leaf: Sendable {
        case paragraph, indentedCode, html
        /// Only for the rest of a line.
        case heading(level: Int)
        case fence([UInt8])
        case table(header: [UInt8], rule: [UInt8])

        var isCode: Bool {
            switch self {
            case .fence, .indentedCode: true
            default: false
            }
        }

        var isTable: Bool { if case .table = self { true } else { false } }
    }

    var containers: [Container] = []
    var leaf: Leaf?
    /// The last item has no text yet. A blank line ends it.
    var endsInEmptyItem = false

    static let htmlStart = Array("<p ".utf8) + MarkdownSource.definitionMark

    /// The lines at the top level need no other line before them.
    var isEmpty: Bool {
        switch leaf {
        case nil, .indentedCode: containers.isEmpty
        default: false
        }
    }

    /// What each line needs to stay in the containers.
    private var prefix: [UInt8] {
        containers.flatMap { container -> [UInt8] in
            switch container {
            case .quote: Array("> ".utf8)
            case .item(let width, _, _): Self.spaces(width)
            }
        }
    }

    /// The lines that open the containers and the block again.
    ///
    /// - Parameter isInLine: The cut is inside a line, so its rest comes right after this text.
    func prelude(isInLine: Bool) -> [UInt8] {
        let lineEnd = [UInt8(ascii: "\n")]
        // The mark is a paragraph without text. A paragraph that was cut continues in it.
        var text = containers.flatMap(Self.opener)
        if case .heading(let level) = leaf {
            text += Array(repeating: UInt8(ascii: "#"), count: level) + Self.spaces(1)
        }
        text += MarkdownSource.definitionMark
        let blank = lineEnd + prefix + lineEnd
        switch leaf {
        case nil:
            text += isInLine ? [] : blank
        case .paragraph, .heading:
            text += isInLine ? [] : lineEnd
        case .indentedCode:
            text += blank
            if isInLine { text += prefix + Self.spaces(4) + MarkdownSource.definitionMark }
        case .html:
            text += lineEnd + prefix + Self.htmlStart + lineEnd
            if isInLine { text += prefix }
        case .fence(let start):
            text += lineEnd + prefix + start + lineEnd
            if isInLine { text += prefix + MarkdownSource.definitionMark }
        case .table(let header, let rule):
            text += blank + prefix + header + lineEnd + prefix + rule + lineEnd
        }
        return text
    }

    private static func spaces(_ count: Int) -> [UInt8] { Array(repeating: UInt8(ascii: " "), count: count) }

    /// The marker of a container, as wide as the first one.
    private static func opener(_ container: Container) -> [UInt8] {
        guard case .item(let width, let delimiter, let number) = container else { return Array("> ".utf8) }
        // CommonMark allows 9 digits, and 4 spaces after a marker.
        let digits = number == nil ? 0 : 1
        let after = min(4, max(width - 1 - digits, 1))
        let more = number == nil ? 0 : min(8, max(width - 2 - after, 0))
        let before = max(width - 1 - digits - more - after, 0)
        let zeros = Array(repeating: UInt8(ascii: "0"), count: more)
        return spaces(before) + (number == nil ? [] : zeros + [UInt8(ascii: "1")]) + [delimiter] + spaces(after)
    }
}

extension MarkdownParser {
    struct Cut {
        /// Where the next segment starts in the text.
        let offset: Int
        let continuation: MarkdownContinuation
    }

    /// Finds the best place for a cut: before a block in the second half, or else in the last block.
    ///
    /// - Parameters:
    ///   - text: The segment, with the lines that opened its containers again.
    ///   - prelude: The size of those lines.
    ///   - onlyTable: Cut only when the text ends in a table.
    /// - Returns: `nil` when there is no such place.
    static func cut(
        _ text: [UInt8], prelude: Int, continuation: MarkdownContinuation?, firstNumber: Int?,
        place: MarkdownSegment.CutPlace, onlyTable: Bool, limits: MarkdownLimits
    ) -> Cut? {
        let marked = MarkdownSource.markDefinitions(text[...])
        return read(marked, extensions: ["table"]) { document in
            let finder = CutFinder(
                lines: TextFinder(source: marked), reopened: continuation?.containers ?? [],
                firstNumber: firstNumber, isInLine: place == .inLine, limits: limits
            )
            let lineCount = finder.lines.count
            if place != .best {
                return Cut(offset: text.count, continuation: finder.continuation(at: lineCount + 1, in: document))
            }
            if onlyTable {
                guard finder.continuation(at: lineCount + 1, in: document).leaf?.isTable == true else { return nil }
            }
            let first = text[..<prelude].count { $0 == UInt8(ascii: "\n") } + 1
            guard let line = finder.cutLine(after: first, source: marked, in: document) else { return nil }
            var offset = 0
            for _ in 1..<line { offset = text[offset...].firstIndex(of: UInt8(ascii: "\n"))! + 1 }
            return Cut(offset: offset, continuation: finder.continuation(at: line, in: document))
        } ?? nil
    }
}

private struct CutFinder {
    let lines: TextFinder
    let reopened: [MarkdownContinuation.Container]
    let firstNumber: Int?
    let isInLine: Bool
    let limits: MarkdownLimits

    func cutLine(after first: Int, source: [UInt8], in document: Node) -> Int? {
        let half = lines.start(of: first) + (source.count - lines.start(of: first)) / 2
        func isGood(_ line: Int) -> Bool { line > first && line <= lines.count && lines.start(of: line) >= half }

        let (starts, texts) = lines.blocks(in: document)
        if let line = starts.last(where: isGood) { return line }
        guard lines.count > first else { return nil }
        switch continuation(at: lines.count + 1, in: document).leaf {
        case .paragraph:
            // No style, link or code goes across this line.
            let breaks = MarkdownSource(source[...], texts: texts, isStreaming: false).breaks
            return breaks.lazy.reversed().map(lines.line).first(where: isGood) ?? lines.count
        case .table:
            // The header and the line below it stay together.
            return leaf(at: lines.count, in: document).flatMap { table in
                let header = lines.headerLine(of: table)
                if lines.count >= header + 2 { return lines.count }
                return header > first ? header : nil
            }
        case nil where leaf(at: lines.count, in: document).map(cmark_node_get_type) == CMARK_NODE_HEADING:
            // The line below a title stays with it.
            return lines.count + 1
        default:
            // The first line of a block alone would show an empty block.
            return starts.last == lines.count - 1 && lines.count - 1 > first ? lines.count - 1 : lines.count
        }
    }

    /// The last block that starts at or before a line.
    private func leaf(at line: Int, in document: Node) -> Node? {
        var node = document
        while let child = lastChild(of: node, at: line) { node = child }
        return node == document ? nil : node
    }

    private func lastChild(of parent: Node, at line: Int) -> Node? {
        guard isContainer(parent) else { return nil }
        var child = cmark_node_last_child(parent)
        while let node = child, !(1...line).contains(Int(cmark_node_get_start_line(node))) { child = cmark_node_previous(node) }
        return child
    }

    private func isContainer(_ node: Node) -> Bool {
        [CMARK_NODE_DOCUMENT, CMARK_NODE_LIST, CMARK_NODE_ITEM, CMARK_NODE_BLOCK_QUOTE].contains(cmark_node_get_type(node))
    }

    /// What is open before a line.
    func continuation(at line: Int, in document: Node) -> MarkdownContinuation {
        var result = MarkdownContinuation()
        var parent = document
        var isReopened = true
        while let node = lastChild(of: parent, at: line) {
            guard Int(cmark_node_get_start_line(node)) < line else { break }
            isReopened = isReopened && cmark_node_previous(node) == nil
            switch cmark_node_get_type(node) {
            case CMARK_NODE_BLOCK_QUOTE:
                result.containers.append(.quote)
                parent = node
            case CMARK_NODE_LIST:
                // Before a new item, the item before it is open, so the list and its numbers continue.
                guard let item = lastChild(of: node, at: line - 1) else { return result }
                let level = result.containers.count
                result.containers.append(container(item, in: node, reopenedAt: isReopened ? level : nil))
                guard lastChild(of: node, at: line) == item else { return result }
                isReopened = isReopened && cmark_node_previous(item) == nil
                result.endsInEmptyItem = cmark_node_first_child(item) == nil
                parent = item
            default:
                result.leaf = leaf(node, at: line)
                // A blank line ends each block other than code.
                if result.leaf?.isCode == false, lines.isBlank(line - 1) { result.leaf = nil }
                return result
            }
        }
        return result
    }

    private func container(_ item: Node, in list: Node, reopenedAt level: Int?) -> MarkdownContinuation.Container {
        let place = item.pointee.as.list
        let width = Int(place.marker_offset) + Int(place.padding)
        guard cmark_node_get_list_type(list) == CMARK_ORDERED_LIST else {
            return .item(width: width, delimiter: UInt8(ascii: "-"), number: nil)
        }
        var number = Int(cmark_node_get_list_start(list))
        if let level {
            if level < reopened.count, case .item(_, _, let before?) = reopened[level] {
                number = before
            } else if level == 0, let firstNumber {
                number = firstNumber
            }
        }
        var before = cmark_node_previous(item)
        while let node = before {
            number += 1
            before = cmark_node_previous(node)
        }
        let isParenthesis = cmark_node_get_list_delim(list) == CMARK_PAREN_DELIM
        return .item(width: width, delimiter: isParenthesis ? UInt8(ascii: ")") : UInt8(ascii: "."), number: number)
    }

    private func leaf(_ node: Node, at line: Int) -> MarkdownContinuation.Leaf? {
        switch cmark_node_get_type(node) {
        case CMARK_NODE_PARAGRAPH:
            return .paragraph
        case CMARK_NODE_HEADING:
            guard line > lines.count, isInLine else { return nil }
            return node.pointee.as.heading.setext ? .paragraph : .heading(level: Int(cmark_node_get_heading_level(node)))
        case CMARK_NODE_THEMATIC_BREAK:
            return nil
        case CMARK_NODE_HTML_BLOCK:
            return .html
        case CMARK_NODE_CODE_BLOCK:
            var length: Int32 = 0, offset: Int32 = 0
            var character: CChar = 0
            guard cmark_node_get_fenced(node, &length, &offset, &character) != 0 else { return .indentedCode }
            let info = cmark_node_get_fence_info(node).map { String(cString: $0) } ?? ""
            let language = info.split(whereSeparator: \.isWhitespace).first ?? ""
            return .fence(
                Array(repeating: UInt8(ascii: " "), count: Int(offset))
                    + Array(repeating: UInt8(bitPattern: character), count: Int(length)) + Array(language.utf8)
            )
        default:
            let header = lines.headerLine(of: node)
            guard line >= header + 2 else { return .paragraph }
            let count = Int(cmark_gfm_extensions_get_table_columns(node))
            let letters = cmark_gfm_extensions_get_table_alignments(node)
            let rule = (0..<count).map { column in
                switch letters?[column] {
                case UInt8(ascii: "l"): ":-|"
                case UInt8(ascii: "c"): ":-:|"
                case UInt8(ascii: "r"): "-:|"
                default: "-|"
                }
            }
            var text = lines.header(of: node)
            if text.count > limits.headerBytes {
                let cell = MarkdownSource.definitionMark + [UInt8(ascii: "|")]
                text = [UInt8(ascii: "|")] + (0..<count).flatMap { _ in cell }
            }
            return .table(header: text, rule: Array(("|" + rule.joined()).utf8))
        }
    }
}
