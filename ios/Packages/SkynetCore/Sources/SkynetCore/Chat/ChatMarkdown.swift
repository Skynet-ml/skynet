import Foundation

/// A Markdown text that grows. `MarkdownDocument` of SkynetUI is the one of the app. SkynetCore does not know
/// it, because this package has no parser and no views.
public protocol ChatMarkdownDocument: Sendable {
    associatedtype Section: ChatMarkdownSection

    init()
    /// The blocks, some in each section. Text that comes later changes only the last sections.
    var sections: [Section] { get }
    mutating func append(_ text: String)
    /// Shows the end of the text as it is written, with no guess about what comes next.
    mutating func finish()
}

public protocol ChatMarkdownSection: Equatable, Sendable {
    /// The id stays the same while the text grows, and no other block of the text has it.
    associatedtype Block: Identifiable, Equatable, Sendable where Block.ID == Int

    var blocks: [Block] { get }
}

/// One block of an answer or a plan, as one row of the list.
public struct ChatMarkdownBlock<Block: Equatable & Sendable>: Equatable, Sendable {
    public enum Text: Equatable, Sendable {
        case answer, plan
    }

    public let text: Text
    public let block: Block
    /// The first block of its text.
    public let isFirst: Bool
    /// The stored message of an answer, for a report about it.
    public internal(set) var messageID: Int?
}

/// The rows of one Markdown text. It gives the document only the new text, and it makes only the rows of the
/// sections that changed.
struct ChatMarkdownRows<Document: ChatMarkdownDocument> {
    typealias Block = Document.Section.Block
    typealias Item = ChatFeedItem<Block>

    private(set) var items: [Item] = []

    private let id: String
    private let kind: ChatMarkdownBlock<Block>.Text
    private var messageID: Int?
    private var text = ""
    private var isStreaming = false
    /// Nil when the text does not grow any more.
    private var document: Document?
    private var sections: [Document.Section] = []
    /// How many rows each section has.
    private var counts: [Int] = []

    /// - Parameter id: The id of the text. The first block has it too, so it is the same before the first cut.
    init(id: String, _ kind: ChatMarkdownBlock<Block>.Text) {
        (self.id, self.kind) = (id, kind)
    }

    mutating func update(_ new: String, isStreaming: Bool) {
        let isLonger = new.utf8.count > text.utf8.count
        let goesOn = new.begins(with: text)
        if goesOn, !isLonger, isStreaming == self.isStreaming { return }
        // The server can take text back, and a reload can bring another text. Then the document is wrong.
        if document == nil || !goesOn {
            (document, text, sections, counts, items) = (Document(), "", [], [], [])
        }
        document?.append(String(Substring(new.utf8.dropFirst(text.utf8.count))))
        if !isStreaming { document?.finish() }
        (text, self.isStreaming) = (new, isStreaming)
        show(document?.sections ?? [])
        // The rows are enough for a text that is whole, and a chat has hundreds of them.
        if !isStreaming { (document, sections, counts) = (nil, [], []) }
    }

    /// The id of an answer comes when the server stored it, and the text is then often the same.
    mutating func setMessage(_ id: Int?) {
        guard id != messageID else { return }
        messageID = id
        for index in items.indices {
            guard case .markdown(let row, var block) = items[index] else { continue }
            block.messageID = id
            items[index] = .markdown(id: row, block)
        }
    }

    private mutating func show(_ new: [Document.Section]) {
        let same = zip(new, sections).prefix { $0 == $1 }.count
        counts.removeSubrange(same...)
        items.removeSubrange(counts.reduce(0, +)...)
        for section in new[same...] {
            for block in section.blocks {
                let isFirst = items.isEmpty
                items.append(
                    .markdown(
                        id: isFirst ? id : "\(id)#\(block.id)",
                        ChatMarkdownBlock(text: kind, block: block, isFirst: isFirst, messageID: messageID)))
            }
            counts.append(section.blocks.count)
        }
        sections = new
    }
}

extension String {
    /// Compares the bytes. `hasPrefix` compares characters, which is slow for each piece of a long answer.
    func begins(with other: String) -> Bool {
        let fast = utf8.withContiguousStorageIfAvailable { text in
            other.utf8.withContiguousStorageIfAvailable { other in
                text.count >= other.count
                    && (other.isEmpty || memcmp(text.baseAddress!, other.baseAddress!, other.count) == 0)
            }
        }
        return (fast ?? nil) ?? utf8.starts(with: other.utf8)
    }
}
