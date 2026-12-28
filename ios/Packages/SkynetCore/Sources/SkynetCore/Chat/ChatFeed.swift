import Foundation

/// One row on the screen. The work of an answer is one row, and each of its steps is one more while it is open,
/// so that a turn with hundreds of steps stays a list and never becomes one very high row.
public enum ChatFeedItem<Block: Equatable & Sendable>: Sendable, Equatable, Identifiable {
    // The two large values are `indirect`, because a long answer copies thousands of items for each piece.
    indirect case row(ChatRow, isOpen: Bool)
    /// `depth` is 1 for a call that another call made.
    indirect case step(id: String, ChatWork.Item, depth: Int)
    /// Plain text: a message of the person, or what the agent said in its work. A long one has several of them.
    /// The first one has the id of its row or step.
    case text(id: String, ChatTextPart, depth: Int)
    /// One block of an answer or a plan. The first one has the id of its row.
    case markdown(id: String, ChatMarkdownBlock<Block>)

    public var id: String {
        switch self {
        case let .row(row, _): row.id
        case let .step(id, _, _): id
        case let .text(id, _, _): id
        case let .markdown(id, _): id
        }
    }

    /// The row goes on with the text of the row before it, so it needs less space above.
    public var isContinuation: Bool {
        if case let .markdown(_, block) = self { !block.isFirst } else { false }
    }
}

/// The rows of a chat with the open and the folded work. It does nothing again for rows that did not change:
/// the rows before the newest turn cost nothing while the turn streams.
public struct ChatFeed<Document: ChatMarkdownDocument> {
    public typealias Item = ChatFeedItem<Document.Section.Block>

    public private(set) var earlier: [Item] = []
    public private(set) var turn: [Item] = []
    /// The row that was the first one before older messages came. The list puts it back at its place.
    public private(set) var olderAnchor: String?

    private var earlierRows: [ChatRow] = []
    private var turnRows: [ChatRow] = []
    private var isWorking = false
    private var anchorRow: String?
    private var open: Set<String> = []
    // What each text gave the last time, by the id of its row or step. Without it, each piece of an answer
    // reads it from the start, and each older page reads all answers again.
    private var plain: [String: ChatTextCutter] = [:]
    private var markdown: [String: ChatMarkdownRows<Document>] = [:]
    private var earlierTexts: Set<String> = []
    private var turnTexts: Set<String> = []

    public init() {}

    public mutating func update(_ state: ChatModel.State) {
        if anchorRow != state.olderAnchor {
            anchorRow = state.olderAnchor
            // Not every row of the chat has a row on the screen, so the anchor comes from the screen.
            olderAnchor = anchorRow == nil ? nil : (earlier.first ?? turn.first)?.id
        }
        let changesEarlier = earlierRows != state.earlierRows
        let changesTurn = turnRows != state.turnRows || isWorking != state.isWorking
        (earlierRows, turnRows, isWorking) = (state.earlierRows, state.turnRows, state.isWorking)
        if changesEarlier { (earlier, earlierTexts) = items(earlierRows, isWorking: false) }
        if changesTurn { (turn, turnTexts) = items(turnRows, isWorking: isWorking) }
        forgetOldTexts()
    }

    /// Open or fold the work of an answer.
    public mutating func toggle(_ id: String) {
        if open.remove(id) == nil { open.insert(id) }
        (earlier, earlierTexts) = items(earlierRows, isWorking: false)
        (turn, turnTexts) = items(turnRows, isWorking: isWorking)
        forgetOldTexts()
    }

    public func item(_ id: String) -> Item? {
        turn.first { $0.id == id } ?? earlier.first { $0.id == id }
    }

    /// After both lists: a turn that ended goes to the earlier rows, and it keeps what its texts gave.
    private mutating func forgetOldTexts() {
        guard plain.count + markdown.count != earlierTexts.count + turnTexts.count else { return }
        plain = plain.filter { earlierTexts.contains($0.key) || turnTexts.contains($0.key) }
        markdown = markdown.filter { earlierTexts.contains($0.key) || turnTexts.contains($0.key) }
    }

    /// The items, and the ids of the texts in them.
    private mutating func items(_ rows: [ChatRow], isWorking: Bool) -> ([Item], Set<String>) {
        var items: [Item] = []
        var texts: Set<String> = []
        // The other answers of a turn ended at a message of the person.
        let streamed = isWorking ? rows.last { if case .answer = $0.content { true } else { false } }?.id : nil

        func add(_ text: String, _ row: ChatRow, _ kind: ChatMarkdownBlock<Document.Section.Block>.Text) {
            // In place: a second copy would make each piece copy the whole document.
            markdown[row.id, default: ChatMarkdownRows(id: row.id, kind)]
                .update(text, isStreaming: row.id == streamed)
            markdown[row.id]?.setMessage(row.messageID)
            items += markdown[row.id]?.items ?? []
            texts.insert(row.id)
        }
        func add(
            _ text: String, _ id: String, depth: Int = 0, _ kind: (_ isLast: Bool) -> ChatTextPart.Kind
        ) {
            var parts = plain[id, default: ChatTextCutter()].parts(text)
            texts.insert(id)
            // A message can have only files.
            if parts.isEmpty { parts = [""] }
            for (index, part) in parts.enumerated() {
                items.append(
                    .text(
                        id: index == 0 ? id : "\(id)#\(index)",
                        ChatTextPart(kind: kind(index == parts.count - 1), text: part, isFirst: index == 0),
                        depth: depth))
            }
        }
        func add(_ step: ChatWork.Item, in parent: String, depth: Int) {
            let id = "\(parent)/\(step.id)"
            if case let .narration(_, part) = step {
                guard !part.text.allSatisfy(\.isWhitespace) else { return }
                add(part.text, id, depth: min(depth, 1)) { _ in .narration }
                return
            }
            items.append(.step(id: id, step, depth: min(depth, 1)))
            guard case let .tool(tool) = step else { return }
            for child in tool.children { add(.tool(child), in: id, depth: depth + 1) }
        }
        for row in rows where row.isShown {
            switch row.content {
            case let .answer(text): add(text, row, .answer)
            case let .plan(text): add(text, row, .plan)
            case let .user(message): add(message.shownText, row.id) { .user(files: $0 ? message.shownFiles : []) }
            default:
                let isOpen = open.contains(row.id)
                items.append(.row(row, isOpen: isOpen))
                guard isOpen, case let .work(work) = row.content else { continue }
                for step in work.items { add(step, in: row.id, depth: 0) }
            }
        }
        return (items, texts)
    }
}

extension ChatRow {
    /// An empty row would still take the height of a row.
    var isShown: Bool {
        switch content {
        case let .startSteps(steps): ChatStart(steps) != nil
        case let .notice(notice): !notice.message.isEmpty || notice.textKey != nil
        default: true
        }
    }
}

/// Tells whether the feed shows its end, from the numbers of the scroll view.
///
/// New text makes the content higher than the screen for a moment, and the keyboard makes the screen smaller.
/// The person did not move then, so the feed still counts as at its end. Only a move up leaves the end.
public struct ChatEndTracker: Sendable, Equatable {
    public struct Place: Sendable, Equatable {
        /// How far the content is scrolled.
        public var offset: Double
        /// The height of the visible part.
        public var screen: Double
        /// The height of the content.
        public var content: Double

        public init(offset: Double, screen: Double, content: Double) {
            (self.offset, self.screen, self.content) = (offset, screen, content)
        }
    }

    /// The last line can be a little below the edge.
    static let slack: Double = 60

    public private(set) var isAtEnd = true
    private var last: Place?

    public init() {}

    /// The app put the end on the screen.
    public mutating func showEnd() { isAtEnd = true }

    /// Take the new place. True when the app must put the end back on the screen.
    public mutating func move(_ place: Place) -> Bool {
        defer { last = place }
        if place.content - place.offset - place.screen <= Self.slack {
            isAtEnd = true
            return false
        }
        guard let last else { return false }
        let sameSize = abs(place.screen - last.screen) < 1 && abs(place.content - last.content) < 1
        if sameSize, place.offset < last.offset - 1 { isAtEnd = false }
        return isAtEnd && abs(place.screen - last.screen) >= 1
    }
}

/// Keeps the rows at their place on the screen when older messages come above them.
///
/// `ScrollViewProxy.scrollTo(_:anchor:)` puts one point of a row on the same point of the screen, both as a
/// part of the height. So a row with its top at `top` needs the part `y` with `y * height + top == y * screen`.
public struct ChatPlaceAnchor: Sendable, Equatable {
    /// The place of one row before the change. `top` counts from the top of the visible part of the list.
    public struct Row: Sendable, Equatable {
        public var id: String
        public var top: Double
        public var height: Double

        public init(id: String, top: Double, height: Double) {
            (self.id, self.top, self.height) = (id, top, height)
        }
    }

    public let id: String
    /// The part of the height that `scrollTo` takes. It can be outside 0...1 when a row is only partly visible.
    public let y: Double

    public init(id: String, y: Double) {
        (self.id, self.y) = (id, y)
    }

    /// Takes a visible row, and rather one whose part is inside 0...1: a row that is fully visible, or one that
    /// fills the screen. Nil when no row can hold the place.
    public init?(rows: [Row], screen: Double) {
        func outside(_ y: Double) -> Double { max(0, -y, y - 1) }
        let anchors = rows
            // A row as high as the screen has the same place for each part.
            .filter { $0.top + $0.height > 0 && $0.top < screen && abs(screen - $0.height) >= 1 }
            .map { Self(id: $0.id, y: $0.top / (screen - $0.height)) }
        guard let best = anchors.min(by: { outside($0.y) < outside($1.y) }) else { return nil }
        self = best
    }
}
