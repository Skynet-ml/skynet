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
        _ = extensions
        let source = MarkdownSource(text, isStreaming: isStreaming).output
        guard let parser = cmark_parser_new(CMARK_OPT_STRIKETHROUGH_DOUBLE_TILDE) else { return [] }
        defer { cmark_parser_free(parser) }
        for name in ["table", "strikethrough", "autolink", "tasklist"] {
            cmark_parser_attach_syntax_extension(parser, cmark_find_syntax_extension(name))
        }
        source.withUnsafeBytes { bytes in
            cmark_parser_feed(parser, bytes.bindMemory(to: CChar.self).baseAddress, bytes.count)
        }
        guard let document = cmark_parser_finish(parser) else { return [] }
        defer { cmark_node_free(document) }
        return Reader(source: source).contents(in: document, depth: 0, firstNumber: firstNumber)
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
