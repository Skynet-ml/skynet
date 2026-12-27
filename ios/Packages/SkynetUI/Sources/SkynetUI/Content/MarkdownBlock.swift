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
}

public struct MarkdownListItem: Equatable, Sendable {
    public enum Marker: Equatable, Sendable {
        case bullet
        case number(Int)
        case task(isDone: Bool)
    }

    public let marker: Marker
    public let blocks: [MarkdownBlock]
}

public struct MarkdownTable: Equatable, Sendable {
    public enum Alignment: Equatable, Sendable { case natural, left, center, right }

    public let alignments: [Alignment]
    public let header: [InlineText]
    public let rows: [[InlineText]]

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

    mutating func append(_ text: String, style: Style, link: URL?) {
        guard !text.isEmpty else { return }
        if let last = runs.last, last.style == style, last.link == link {
            runs[runs.count - 1].text += text
        } else {
            runs.append(Run(text: text, style: style, link: link))
        }
    }
}
