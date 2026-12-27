import Foundation

/// One block of a Markdown text. A list has no block of its own: each item is a block.
/// A long list thus streams and scrolls item by item.
public struct MarkdownBlock: Identifiable, Equatable, Sendable {
    public enum Content: Equatable, Sendable {
        case heading(level: Int, InlineText)
        case paragraph(InlineText)
        case listItem(MarkdownListItem)
        case quote([MarkdownBlock])
        case code(CodeText)
        case table(MarkdownTable)
        case rule
    }

    /// It stays the same while the text grows. It is unique among the blocks of one parent.
    public let id: Int
    public let content: Content

    /// The direction of the first text in the block; `nil` for code.
    var strongDirection: TextDirection? {
        switch content {
        case .heading(_, let text), .paragraph(let text): text.strongDirection
        case .listItem(let item): item.blocks.strongDirection
        case .quote(let blocks): blocks.strongDirection
        case .table(let table): table.direction
        case .code, .rule: nil
        }
    }
}

extension [MarkdownBlock] {
    /// The side of the marker of an item and of the line beside a quote.
    var direction: TextDirection { strongDirection ?? .leftToRight }

    var strongDirection: TextDirection? {
        for block in self { if let direction = block.strongDirection { return direction } }
        return nil
    }
}

public struct MarkdownListItem: Equatable, Sendable {
    public enum Marker: Equatable, Sendable {
        case bullet
        case number(Int)
        case task(isDone: Bool)
        /// The item before this one goes on. A very long item has more than one part.
        case continued
    }

    public let marker: Marker
    public let blocks: [MarkdownBlock]
}

public struct MarkdownTable: Equatable, Sendable {
    public enum Alignment: Equatable, Sendable { case natural, left, center, right }

    public let alignments: [Alignment]
    public let header: [InlineText]
    public let rows: [[InlineText]]
    /// The table before this one goes on. Its header shows again, or is empty when it is very long.
    public let isContinued: Bool

    enum Side { case left, center, right }

    /// Where the text of a column lies on the screen.
    func side(_ column: Int) -> Side {
        switch column < alignments.count ? alignments[column] : .natural {
        case .natural: direction == .leftToRight ? .left : .right
        case .left: .left
        case .center: .center
        case .right: .right
        }
    }

    /// The side where the first column starts.
    public var direction: TextDirection {
        for cell in header { if let direction = cell.strongDirection { return direction } }
        for row in rows { for cell in row { if let direction = cell.strongDirection { return direction } } }
        return .leftToRight
    }
}

/// Text with styles, for one paragraph, heading or table cell.
public struct InlineText: Equatable, Sendable {
    public struct Style: OptionSet, Hashable, Sendable {
        public let rawValue: Int
        public init(rawValue: Int) { self.rawValue = rawValue }

        public static let bold = Style(rawValue: 1)
        public static let italic = Style(rawValue: 2)
        public static let strikethrough = Style(rawValue: 4)
        public static let code = Style(rawValue: 8)
        /// The run is the TeX source of a formula. It also has the `code` style.
        public static let math = Style(rawValue: 16)
    }

    public struct Run: Equatable, Sendable {
        public internal(set) var text: String
        public let style: Style
        /// Only a link that `ContentLink` allows.
        public let link: URL?
    }

    public internal(set) var runs: [Run] = []

    public var text: String { runs.map(\.text).joined() }

    /// The direction of the paragraph. Code decides only when there is no other text.
    public var direction: TextDirection { strongDirection ?? .leftToRight }

    var strongDirection: TextDirection? {
        for run in runs where !run.style.contains(.code) {
            if let direction = TextDirection.firstStrong(in: run.text) { return direction }
        }
        return nil
    }

    /// The runs with invisible marks that keep the direction of the paragraph and the order in its code.
    ///
    /// iOS 18 has no API for the direction of a text. Only for the screen, not for a copy.
    var displayRuns: [Run] {
        let natural = TextDirection.firstStrong(in: text) ?? .leftToRight
        guard direction == .rightToLeft || natural != direction else { return runs }
        var result = runs.map { run in
            var run = run
            if run.style.contains(.code) { run.text = "\u{2066}\(run.text)\u{2069}" }
            return run
        }
        if natural != direction, !result.isEmpty {
            result[0].text = (direction == .rightToLeft ? "\u{200F}" : "\u{200E}") + result[0].text
        }
        return result
    }

    mutating func append(_ text: String, style: Style, link: URL?) {
        guard !text.isEmpty else { return }
        if let last = runs.last, last.style == style, last.link == link {
            runs[runs.count - 1].text += text
        } else {
            runs.append(Run(text: text, style: style, link: link))
        }
    }
}
