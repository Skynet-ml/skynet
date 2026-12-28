import Foundation
import Testing

@testable import SkynetCore

/// A document with a block for each paragraph and three blocks in a section. A streamed text hides an open "*".
/// The tests of SkynetUI use the real document.
struct FakeMarkdown: ChatMarkdownDocument {
    struct Block: Identifiable, Equatable, Sendable {
        let id: Int
        var text: String
    }

    struct Section: ChatMarkdownSection {
        var blocks: [Block]
    }

    /// Counts the bytes that the documents of one test get.
    final class Counter: @unchecked Sendable {
        var bytes = 0
    }

    @TaskLocal static var counter: Counter?

    private(set) var sections: [Section] = []
    private var text = ""

    init() {}

    mutating func append(_ new: String) {
        Self.counter?.bytes += new.utf8.count
        text += new
        show(isStreaming: true)
    }

    mutating func finish() { show(isStreaming: false) }

    private mutating func show(isStreaming: Bool) {
        var place = 0
        var blocks: [Block] = []
        for paragraph in text.components(separatedBy: "\n\n") {
            blocks.append(Block(id: place, text: paragraph))
            place += paragraph.utf8.count + 2
        }
        if isStreaming, blocks.last?.text.last == "*" { blocks[blocks.count - 1].text.removeLast() }
        blocks.removeAll { $0.text.isEmpty }
        sections = stride(from: 0, to: blocks.count, by: 3).map { Section(blocks: Array(blocks[$0...].prefix(3))) }
    }
}

@MainActor
@Suite struct ChatMarkdownRowsTests {
    typealias Feed = ChatFeed<FakeMarkdown>

    private func state(
        earlier: [ChatRow] = [], turn: [ChatRow], isWorking: Bool = false
    ) -> ChatModel.State {
        var state = ChatModel.State()
        (state.earlierRows, state.turnRows, state.isWorking) = (earlier, turn, isWorking)
        return state
    }

    private func answer(_ text: String, _ id: String = "a") -> ChatRow { ChatRow(id: id, content: .answer(text)) }

    private func texts(_ items: [Feed.Item]) -> [String] {
        items.compactMap { if case let .markdown(_, block) = $0 { block.block.text } else { nil } }
    }

    private func read(_ work: () -> Void) -> Int {
        let counter = FakeMarkdown.Counter()
        FakeMarkdown.$counter.withValue(counter, operation: work)
        return counter.bytes
    }

    private static let text = (0..<9).map { "Part \($0) *b* \u{5E9}\u{5DC}\u{5D5}\u{5DD}" }.joined(separator: "\n\n")

    /// Each cut of the text, also in the middle of a character's accents.
    @Test(arguments: [1, 2, 7, 1000])
    func aTextThatStreamsGivesTheRowsOfTheWholeText(step: Int) {
        var whole = Feed()
        whole.update(state(turn: [answer(Self.text)]))
        var feed = Feed()
        var end = Self.text.unicodeScalars.startIndex
        var before: [Feed.Item] = []
        while end < Self.text.endIndex {
            end = Self.text.unicodeScalars.index(end, offsetBy: step, limitedBy: Self.text.endIndex)
                ?? Self.text.endIndex
            feed.update(state(turn: [answer(String(Self.text[..<end]))], isWorking: true))
            #expect(feed.turn.map(\.id).starts(with: before.map(\.id)))
            #expect(Set(feed.turn.map(\.id)).count == feed.turn.count)
            before = feed.turn
        }
        feed.update(state(turn: [answer(Self.text)], isWorking: false))
        #expect(feed.turn == whole.turn)
        #expect(texts(feed.turn) == Self.text.components(separatedBy: "\n\n"))
        #expect(feed.turn.first?.id == "a")
        #expect(feed.turn.map(\.isContinuation) == [false] + Array(repeating: true, count: 8))
    }

    @Test func theDocumentGetsOnlyTheNewText() {
        var feed = Feed()
        var text = ""
        let bytes = read {
            for character in Self.text {
                text.append(character)
                feed.update(state(turn: [answer(text)], isWorking: true))
            }
        }
        #expect(bytes == text.utf8.count)
    }

    /// The server takes text back, and a new log or a reload brings the text from its start or another one.
    @Test func anotherTextMakesANewDocument() {
        var feed = Feed()
        for text in ["One\n\nTwo", "One\n\nTw", "One\n\nThree", "O", "", "New\n\nOne", "New\n\nOne\n\nTwo"] {
            feed.update(state(turn: [answer(text)], isWorking: true))
            #expect(texts(feed.turn) == text.components(separatedBy: "\n\n").filter { !$0.isEmpty })
        }
    }

    @Test func theEndOfTheTurnShowsTheTextAsWritten() {
        var feed = Feed()
        feed.update(state(turn: [answer("a *")], isWorking: true))
        #expect(texts(feed.turn) == ["a "])
        feed.update(state(turn: [answer("a *")]))
        #expect(texts(feed.turn) == ["a *"])
        // The same text can still go on, such as after a rejoin.
        feed.update(state(turn: [answer("a *b* *")], isWorking: true))
        #expect(texts(feed.turn) == ["a *b* "])
    }

    /// Only the last answer of the turn grows. One before a message of the person is whole.
    @Test func anAnswerBeforeASteerIsWhole() {
        let plan = ChatRow(id: "p", content: .plan("1 *"))
        var feed = Feed()
        feed.update(state(turn: [plan, answer("a *"), answer("b *", "b")], isWorking: true))
        #expect(texts(feed.turn) == ["1 *", "a *", "b "])
        guard case let .markdown(_, block)? = feed.turn.first else { Issue.record("no plan"); return }
        #expect(block.text == .plan)
        #expect(block.isFirst)
    }

    /// The server stores an answer after its last piece, so the id comes without new text.
    @Test func theMessageOfAnAnswerComesLater() {
        func messages(_ feed: Feed) -> [Int?] {
            feed.turn.compactMap { if case let .markdown(_, block) = $0 { block.messageID } else { nil } }
        }
        var feed = Feed()
        var row = answer(Self.text)
        feed.update(state(turn: [row], isWorking: true))
        feed.update(state(turn: [row]))
        #expect(messages(feed) == Array(repeating: nil, count: 9))
        row.messageID = 7
        #expect(read { feed.update(state(turn: [row])) } == 0)
        #expect(messages(feed) == Array(repeating: 7, count: 9))
        // Another text makes new blocks, and they have the id too.
        var longer = answer(Self.text + "\n\nEnd")
        longer.messageID = 7
        feed.update(state(turn: [longer]))
        #expect(messages(feed) == Array(repeating: 7, count: 10))
    }

    /// An older page, or work that opens, must not read each answer of the chat again.
    @Test func aKnownAnswerIsNotReadAgain() {
        var feed = Feed()
        let old = (0..<50).map { answer(Self.text, "m\($0)") }
        feed.update(state(earlier: old, turn: [answer(Self.text)], isWorking: true))
        let rows = feed.earlier
        let older = read {
            feed.toggle("w")
            feed.update(state(earlier: [answer("Older", "o")] + old, turn: [answer(Self.text)], isWorking: true))
        }
        #expect(older == 5)
        #expect(Array(feed.earlier.dropFirst()) == rows)
        // The turn ends, and a new one comes. Its answer goes to the earlier rows with the same names.
        let ids = feed.turn.map(\.id)
        feed.update(state(turn: [answer(Self.text)]))
        #expect(read { feed.update(state(earlier: [answer(Self.text)], turn: [answer("Next", "n")])) } == 4)
        #expect(feed.earlier.map(\.id) == ids)
    }

    @Test func theAnchorOfOlderMessagesIsABlockOfALongAnswer() {
        var feed = Feed()
        feed.update(state(turn: [answer(Self.text, "b")]))
        let ids = feed.turn.map(\.id)
        var next = state(turn: [answer(Self.text), answer(Self.text, "b")])
        next.olderAnchor = "b"
        feed.update(next)
        #expect(feed.olderAnchor == "b")
        // Each row that can hold the place is still there.
        #expect(feed.turn.map(\.id).suffix(ids.count) == ids[...])
    }
}
