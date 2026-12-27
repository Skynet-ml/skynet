import Foundation
import Testing

@testable import SkynetCore

@Suite struct ChatTextPartsTests {
    /// The parts of a text that arrives in pieces of `step` characters.
    private func stream(_ text: String, step: Int) -> [String] {
        var cutter = ChatTextCutter()
        var parts: [String] = []
        var end = text.startIndex
        while end < text.endIndex {
            end = text.index(end, offsetBy: step, limitedBy: text.endIndex) ?? text.endIndex
            let new = cutter.parts(String(text[..<end]))
            // Only the last part can change.
            #expect(new.starts(with: parts.dropLast()))
            parts = new
        }
        return parts
    }

    private func visible(_ text: some StringProtocol) -> String { String(text.filter { !$0.isNewline }) }

    private static let paragraphs = (0..<400).map { "Paragraph \($0): " + String(repeating: "word ", count: 50) }
        .joined(separator: "\n\n")
    private static let code = "Look:\n\n```swift\n"
        + (0..<900).map { "let value\($0) = \($0)\n\n" }.joined() + "```"
    static let texts = [
        paragraphs, code, String(repeating: "x", count: 50_000), String(repeating: "word ", count: 9_000),
        String(repeating: "\u{1F1EE}\u{1F1F1}", count: 5_000),
        String(repeating: "\u{5E9}\u{5DC}\u{5D5}\u{5DD} ", count: 6_000),
        String(repeating: "a line\r\n", count: 5_000), "e" + String(repeating: "\u{301}", count: 20_000),
        String(repeating: "\n", count: 20_000), String(repeating: "```\ncode\n", count: 3_000),
    ]

    @Test(arguments: texts)
    func aLongTextLosesNothing(text: String) {
        var cutter = ChatTextCutter()
        let parts = cutter.parts(text)
        #expect(parts.count > 1)
        #expect(parts.allSatisfy { $0.utf8.count <= ChatTextCutter.largest })
        #expect(visible(parts.joined()).unicodeScalars.elementsEqual(visible(text).unicodeScalars))
    }

    @Test(arguments: [texts[0], texts[1], texts[3], texts[6]], [7, 900])
    func theCutsDoNotMoveWhileTheTextArrives(text: String, step: Int) {
        var cutter = ChatTextCutter()
        #expect(stream(text, step: step) == cutter.parts(text))
    }

    @Test func aShortTextIsOnePart() {
        var cutter = ChatTextCutter()
        #expect(cutter.parts("").isEmpty)
        #expect(cutter.parts("a\n\nb\n") == ["a\n\nb\n"])
    }

    @Test func anotherTextStartsAgain() {
        var cutter = ChatTextCutter()
        _ = cutter.parts(Self.paragraphs)
        let other = "New " + Self.paragraphs
        var fresh = ChatTextCutter()
        #expect(cutter.parts(other) == fresh.parts(other))
        #expect(cutter.parts("Short") == ["Short"])
    }

    @Test func theCutsAreAtEmptyLines() {
        var cutter = ChatTextCutter()
        #expect(cutter.parts(Self.paragraphs).allSatisfy { $0.hasPrefix("Paragraph") })
    }

    // MARK: The feed

    private func file(_ name: String, _ kind: String = "file") -> ChatToolMedia {
        var fields = ChatFields(["name": .string(name), "kind": .string(kind)])
        return ChatToolMedia(&fields)!
    }

    private func state(_ rows: [ChatRow]) -> ChatModel.State {
        var state = ChatModel.State()
        state.turnRows = rows
        return state
    }

    private func part(_ item: ChatFeedItem<FakeMarkdown.Block>) -> ChatTextPart? {
        if case let .text(_, part, _) = item { part } else { nil }
    }

    @Test func eachLongTextOfTheFeedHasSeveralRows() throws {
        var message = ChatMessage(role: .user, text: Self.paragraphs, id: 1)
        message.media = [file("report.pdf")]
        let narration = ChatWork.Item.narration(index: 0, .init(text: Self.paragraphs, afterTools: 0))
        let empty = ChatWork.Item.narration(index: 1, .init(text: " ", afterTools: 0))
        var feed = ChatFeed<FakeMarkdown>()
        feed.update(
            state([
                ChatRow(id: "u", content: .user(message)),
                ChatRow(id: "w", content: .work(ChatWork(items: [narration, empty], isRunning: false, seconds: nil))),
            ]))
        feed.toggle("w")
        #expect(Set(feed.turn.map(\.id)).count == feed.turn.count)
        for id in ["u", "w/narration-0"] {
            let parts = feed.turn.filter { $0.id == id || $0.id.hasPrefix("\(id)#") }.compactMap(part)
            #expect(parts.count > 2)
            #expect(parts.map(\.isFirst) == [true] + parts.dropFirst().map { _ in false })
        }
        #expect(feed.item("w/narration-1") == nil)
        let user = feed.turn.prefix { $0.id.hasPrefix("u") }.compactMap(part)
        #expect(user.map { if case let .user(files) = $0.kind { files.count } else { -1 } }.last == 1)
        #expect(user.dropLast().allSatisfy { $0.kind == .user(files: []) })
    }

    // MARK: Labels

    @Test func aLabelHasOnlyThePartsThatExist() {
        func spoken(_ text: String, _ files: [ChatToolMedia], isFirst: Bool = true) -> String {
            ChatTextPart(kind: .user(files: files), text: text, isFirst: isFirst).spoken(author: "You")
        }
        let report = file("report.pdf")
        #expect(spoken("", [report]) == "You, report.pdf")
        #expect(spoken(" \n", []) == "You")
        #expect(spoken("Hi", [report, file("", "image")]) == "You, Hi, report.pdf, image")
        #expect(spoken("More", [], isFirst: false) == "More")
        #expect(chatSpoken([nil, "", "a"]) == "a")
    }

    @Test func aLongFirstLineIsNotATitle() {
        let headline = ChatMessage.Part(text: String(repeating: "x", count: 9_000), afterTools: 0).headline
        #expect(headline?.count == 201)
    }
}
