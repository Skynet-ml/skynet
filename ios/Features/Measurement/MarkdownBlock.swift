#if DEVELOPMENT
/// One block of a Markdown text. The split is enough for the fixture; it is not a full parser.
enum MarkdownBlock: Equatable, Sendable {
    case heading(String)
    case paragraph(String)
    case code(String)

    static func split(_ text: String) -> [MarkdownBlock] {
        var blocks: [MarkdownBlock] = []
        var paragraph: [Substring] = []
        var code: [Substring]?

        func endParagraph() {
            if !paragraph.isEmpty { blocks.append(.paragraph(paragraph.joined(separator: "\n"))) }
            paragraph = []
        }

        for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
            if line.hasPrefix("```") {
                if let lines = code {
                    blocks.append(.code(lines.joined(separator: "\n")))
                    code = nil
                } else {
                    endParagraph()
                    code = []
                }
            } else if code != nil {
                code?.append(line)
            } else if line.hasPrefix("## ") {
                endParagraph()
                blocks.append(.heading(String(line.dropFirst(3))))
            } else if line.isEmpty {
                endParagraph()
            } else {
                paragraph.append(line.hasPrefix("- ") ? "• " + line.dropFirst(2) : line)
            }
        }
        endParagraph()
        // The end of a code block is not here yet while the text streams.
        if let code { blocks.append(.code(code.joined(separator: "\n"))) }
        return blocks
    }
}
#endif
