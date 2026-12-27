import Foundation
@preconcurrency import cmark_gfm
@preconcurrency import cmark_gfm_extensions

/// Reads one segment with cmark and copies the result into Swift values.
enum MarkdownParser {
    /// The views nest as deep as the blocks. A deeper block shows its source.
    static let mostDepth = 10

    private static let extensions: Void = cmark_gfm_core_extensions_ensure_registered()

    static func contents(
        of text: ArraySlice<UInt8>, firstNumber: Int?, isStreaming: Bool
    ) -> [MarkdownBlock.Content] {
        guard !text.isEmpty else { return [] }
        let marked = MarkdownSource.markDefinitions(text)
        let texts = read(marked, extensions: ["table"]) { TextFinder(source: marked).texts(in: $0) }
        let source = MarkdownSource(marked[...], texts: texts ?? [], isStreaming: isStreaming).output
        return read(source, extensions: ["table", "strikethrough", "autolink", "tasklist"]) {
            Reader(source: source).contents(in: $0, depth: 0, firstNumber: firstNumber)
        } ?? []
    }

    private static func read<Result>(_ source: [UInt8], extensions names: [String], _ use: (Node) -> Result) -> Result? {
        _ = extensions
        guard let parser = cmark_parser_new(CMARK_OPT_STRIKETHROUGH_DOUBLE_TILDE) else { return nil }
        defer { cmark_parser_free(parser) }
        for name in names { cmark_parser_attach_syntax_extension(parser, cmark_find_syntax_extension(name)) }
        source.withUnsafeBytes { bytes in
            cmark_parser_feed(parser, bytes.bindMemory(to: CChar.self).baseAddress, bytes.count)
        }
        guard let document = cmark_parser_finish(parser) else { return nil }
        defer { cmark_node_free(document) }
        return use(document)
    }
}

/// Finds the places that cmark reads as text.
private struct TextFinder {
    private let source: [UInt8]
    /// The start of each line, and the end of the source.
    private let lines: [Int]
    private var texts: [MarkdownSource.TextRange] = []

    init(source: [UInt8]) {
        self.source = source
        var lines = [0]
        for (index, byte) in source.enumerated() where byte == UInt8(ascii: "\n") { lines.append(index + 1) }
        if lines.last != source.count { lines.append(source.count) }
        self.lines = lines
    }

    /// Goes over the tree with an iterator, because quotes and lists can nest deep.
    func texts(in document: Node) -> [MarkdownSource.TextRange] {
        var finder = self
        let iterator = cmark_iter_new(document)
        defer { cmark_iter_free(iterator) }
        while cmark_iter_next(iterator) != CMARK_EVENT_DONE {
            guard let node = cmark_iter_get_node(iterator) else { break }
            switch cmark_node_get_type(node) {
            case CMARK_NODE_DOCUMENT, CMARK_NODE_LIST, CMARK_NODE_ITEM, CMARK_NODE_BLOCK_QUOTE:
                continue
            case CMARK_NODE_PARAGRAPH, CMARK_NODE_HEADING:
                finder.addText(node)
            case CMARK_NODE_CODE_BLOCK, CMARK_NODE_HTML_BLOCK, CMARK_NODE_THEMATIC_BREAK:
                finder.endLastText(at: lines[Int(cmark_node_get_start_line(node)) - 1])
                continue
            default:
                finder.addTable(node)
            }
            // Goes past the parts of the text.
            cmark_iter_reset(iterator, node, CMARK_EVENT_EXIT)
        }
        return finder.texts
    }

    private mutating func addText(_ node: Node) {
        let first = Int(cmark_node_get_start_line(node))
        // The table after this paragraph adds its text: cmark gives the paragraph no place.
        guard first > 0 else { return }
        var last = first
        while last < Int(cmark_node_get_end_line(node)), !isBlank(last + 1) { last += 1 }
        let isParagraph = cmark_node_get_type(node) == CMARK_NODE_PARAGRAPH
        add(from: start(of: node), to: end(of: last), canGrow: isParagraph)
    }

    private mutating func addTable(_ table: Node) {
        var last = Int(cmark_node_get_start_line(table))
        while last < Int(cmark_node_get_end_line(table)), !isBlank(last + 1) { last += 1 }
        // The place of the table is that of the paragraph that became its header.
        let rows = sequence(first: cmark_node_first_child(table)) { cmark_node_next($0) }.prefix { $0 != nil }.count
        let header = last - rows
        guard header >= Int(cmark_node_get_start_line(table)) else { return }
        if header > Int(cmark_node_get_start_line(table)) {
            add(from: start(of: table), to: end(of: header - 1), canGrow: false)
            addCells(from: contentStart(of: header), line: header)
        } else {
            addCells(from: start(of: table), line: header)
        }
        for line in header + 2..<max(last + 1, header + 2) { addCells(from: contentStart(of: line), line: line) }
    }

    private mutating func addCells(from start: Int, line: Int) {
        var cell = start
        let end = end(of: line)
        for index in start..<end where source[index] == UInt8(ascii: "|") && (index == start || source[index - 1] != UInt8(ascii: "\\")) {
            add(from: cell, to: index, canGrow: false)
            cell = index + 1
        }
        add(from: cell, to: end, canGrow: false)
    }

    private mutating func add(from start: Int, to end: Int, canGrow: Bool) {
        guard start < end else { return }
        endLastText(at: start)
        // The last line of each kind can grow while it has no end.
        let isOpen = end == source.count && (canGrow || source.last != UInt8(ascii: "\n"))
        texts.append(MarkdownSource.TextRange(range: start..<end, canGrow: isOpen))
    }

    /// For cmark, a title with a line below it also has the line after that.
    private mutating func endLastText(at start: Int) {
        guard let last = texts.last, last.range.upperBound > start else { return }
        texts.removeLast()
        guard last.range.lowerBound < start else { return }
        texts.append(MarkdownSource.TextRange(range: last.range.lowerBound..<start, canGrow: false))
    }

    private func start(of node: Node) -> Int {
        min(lines[Int(cmark_node_get_start_line(node)) - 1] + max(Int(cmark_node_get_start_column(node)) - 1, 0), source.count)
    }

    private func end(of line: Int) -> Int { lines[min(line, lines.count - 1)] }

    private func contentStart(of line: Int) -> Int {
        source[lines[line - 1]..<end(of: line)].firstIndex { !MarkdownLine.isSpace($0) && $0 != UInt8(ascii: ">") } ?? end(of: line)
    }

    private func isBlank(_ line: Int) -> Bool {
        line >= lines.count || contentStart(of: line) == end(of: line) || source[contentStart(of: line)] == UInt8(ascii: "\n")
    }
}

private typealias Node = UnsafeMutablePointer<cmark_node>

private struct Reader {
    let source: [UInt8]

    func contents(in parent: Node, depth: Int, firstNumber: Int? = nil) -> [MarkdownBlock.Content] {
        var contents: [MarkdownBlock.Content] = []
        var firstNumber = firstNumber
        for node in children(of: parent) {
            switch cmark_node_get_type(node) {
            case CMARK_NODE_LIST:
                contents += items(of: node, depth: depth, firstNumber: firstNumber)
                firstNumber = nil
            case CMARK_NODE_BLOCK_QUOTE:
                contents.append(depth < MarkdownParser.mostDepth
                    ? .quote(blocks(in: node, depth: depth + 1)) : sourceCode(of: node))
            case CMARK_NODE_CODE_BLOCK:
                let info = string(cmark_node_get_fence_info(node))
                let language = info.split(whereSeparator: \.isWhitespace).first.map(String.init) ?? ""
                contents.append(.code(CodeText(language: language, text: string(cmark_node_get_literal(node)))))
            case CMARK_NODE_HTML_BLOCK:
                var text = InlineText()
                let html = string(cmark_node_get_literal(node)).trimmingCharacters(in: .whitespacesAndNewlines)
                text.append(html, style: [], link: nil)
                contents.append(.paragraph(text))
            case CMARK_NODE_HEADING:
                let text = inlineText(of: node)
                if !text.runs.isEmpty {
                    contents.append(.heading(level: Int(cmark_node_get_heading_level(node)), text))
                }
            case CMARK_NODE_THEMATIC_BREAK:
                contents.append(.rule)
            default:
                if name(of: node) == "table" {
                    contents.append(.table(table(node)))
                } else {
                    let text = inlineText(of: node)
                    if !text.runs.isEmpty { contents.append(.paragraph(text)) }
                }
            }
        }
        return contents
    }

    private func blocks(in parent: Node, depth: Int) -> [MarkdownBlock] {
        contents(in: parent, depth: depth).enumerated().map { MarkdownBlock(id: $0.offset, content: $0.element) }
    }

    private func items(of list: Node, depth: Int, firstNumber: Int?) -> [MarkdownBlock.Content] {
        guard depth < MarkdownParser.mostDepth else { return [sourceCode(of: list)] }
        var number = firstNumber ?? Int(cmark_node_get_list_start(list))
        let isOrdered = cmark_node_get_list_type(list) == CMARK_ORDERED_LIST
        return children(of: list).map { item in
            defer { number += 1 }
            let marker: MarkdownListItem.Marker = if name(of: item) == "tasklist" {
                .task(isDone: cmark_gfm_extensions_get_tasklist_item_checked(item))
            } else {
                isOrdered ? .number(number) : .bullet
            }
            return .listItem(MarkdownListItem(marker: marker, blocks: blocks(in: item, depth: depth + 1)))
        }
    }

    private func table(_ node: Node) -> MarkdownTable {
        let count = Int(cmark_gfm_extensions_get_table_columns(node))
        let letters = cmark_gfm_extensions_get_table_alignments(node)
        let alignments = (0..<count).map { column -> MarkdownTable.Alignment in
            switch letters?[column] {
            case UInt8(ascii: "l"): .left
            case UInt8(ascii: "c"): .center
            case UInt8(ascii: "r"): .right
            default: .natural
            }
        }
        var rows = children(of: node).map { row in children(of: row).map(inlineText) }
        let header = rows.isEmpty ? [] : rows.removeFirst()
        return MarkdownTable(alignments: alignments, header: header, rows: rows)
    }

    private func sourceCode(of node: Node) -> MarkdownBlock.Content {
        let lines = source.split(separator: UInt8(ascii: "\n"), omittingEmptySubsequences: false)
        let first = max(Int(cmark_node_get_start_line(node)) - 1, 0)
        let last = min(max(Int(cmark_node_get_end_line(node)), first + 1), lines.count)
        let text = lines[min(first, last)..<last].joined(separator: [UInt8(ascii: "\n")])
        return .code(CodeText(language: "", text: MarkdownSource.clean(String(decoding: Array(text), as: UTF8.self))))
    }

    /// Goes over the tree with an iterator, because styles can nest thousands of levels.
    private func inlineText(of parent: Node) -> InlineText {
        var result = InlineText()
        var bold = 0, italic = 0, strikethrough = 0
        var links: [URL?] = []
        var imageStarts: [Int] = []
        var length = 0
        let iterator = cmark_iter_new(parent)
        defer { cmark_iter_free(iterator) }

        func add(_ text: String, _ extra: InlineText.Style = []) {
            var style = extra
            if bold > 0 { style.insert(.bold) }
            if italic > 0 { style.insert(.italic) }
            if strikethrough > 0 { style.insert(.strikethrough) }
            length += text.utf8.count
            result.append(text, style: style, link: links.last ?? nil)
        }

        while true {
            let event = cmark_iter_next(iterator)
            guard event != CMARK_EVENT_DONE, let node = cmark_iter_get_node(iterator) else { break }
            if node == parent { continue }
            let step = event == CMARK_EVENT_ENTER ? 1 : -1
            switch cmark_node_get_type(node) {
            case CMARK_NODE_TEXT, CMARK_NODE_HTML_INLINE:
                add(string(cmark_node_get_literal(node)))
            case CMARK_NODE_SOFTBREAK:
                add(" ")
            case CMARK_NODE_LINEBREAK:
                add("\n")
            case CMARK_NODE_CODE:
                let code = rawString(cmark_node_get_literal(node))
                if let tex = tex(in: code) { add(tex, [.code, .math]) } else { add(MarkdownSource.clean(code), .code) }
            case CMARK_NODE_STRONG:
                bold += step
            case CMARK_NODE_EMPH:
                italic += step
            case CMARK_NODE_LINK, CMARK_NODE_IMAGE:
                let isImage = cmark_node_get_type(node) == CMARK_NODE_IMAGE
                if step == 1 {
                    links.append(ContentLink.url(string(cmark_node_get_url(node))))
                    if isImage { imageStarts.append(length) }
                } else {
                    // The view loads no image. The address shows when the description is empty or cannot be a link.
                    if isImage {
                        let address = String(string(cmark_node_get_url(node)).prefix(200))
                        if imageStarts.popLast() == length {
                            add(address)
                        } else if !address.isEmpty, (links.last ?? nil) == nil {
                            add(" (\(address))")
                        }
                    }
                    links.removeLast()
                }
            default:
                if name(of: node) == "strikethrough" { strikethrough += step }
            }
        }
        return result
    }

    private func tex(in code: String) -> String? {
        let bytes = Array(code.utf8)
        guard bytes.starts(with: MarkdownSource.mathStart), bytes.suffix(3) == MarkdownSource.mathEnd[...] else { return nil }
        // Both delimiters have two characters.
        let tex = String(decoding: bytes.dropFirst(5).dropLast(5), as: UTF8.self)
        return MarkdownSource.clean(tex).trimmingCharacters(in: .whitespaces)
    }

    private func children(of parent: Node) -> [Node] {
        Array(sequence(first: cmark_node_first_child(parent)) { cmark_node_next($0) }.prefix { $0 != nil }.compactMap { $0 })
    }

    private func name(of node: Node) -> String { String(cString: cmark_node_get_type_string(node)) }

    private func rawString(_ text: UnsafePointer<CChar>?) -> String { text.map { String(cString: $0) } ?? "" }

    private func string(_ text: UnsafePointer<CChar>?) -> String { MarkdownSource.clean(rawString(text)) }
}
