import Foundation
import Testing

@testable import SkynetCore

@Suite struct ChatTextPartsTests {
    /// The parts of a text that arrives in pieces of `step` characters.
    private func stream(_ text: String, step: Int) -> [ChatTextCutter.Part] {
        var cutter = ChatTextCutter()
        var parts: [ChatTextCutter.Part] = []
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
        #expect(parts.allSatisfy { $0.text.utf8.count <= ChatTextCutter.largest })
        #expect(visible(parts.map(\.text).joined()).unicodeScalars.elementsEqual(visible(text).unicodeScalars))
    }

    @Test(arguments: [texts[0], texts[1], texts[3], texts[6]], [7, 900])
    func theCutsDoNotMoveWhileTheTextArrives(text: String, step: Int) {
        var cutter = ChatTextCutter()
        #expect(stream(text, step: step) == cutter.parts(text))
    }

    @Test func aShortTextIsOnePart() {
        var cutter = ChatTextCutter()
        #expect(cutter.parts("").isEmpty)
        #expect(cutter.parts("a\n\nb\n") == [.init(text: "a\n\nb\n", openFence: nil)])
    }

    @Test func anotherTextStartsAgain() {
        var cutter = ChatTextCutter()
        _ = cutter.parts(Self.paragraphs)
        let other = "New " + Self.paragraphs
        var fresh = ChatTextCutter()
        #expect(cutter.parts(other) == fresh.parts(other))
        #expect(cutter.parts("Short") == [.init(text: "Short", openFence: nil)])
    }

    @Test func theCutsAreAtEmptyLinesOutsideOfCode() {
        var cutter = ChatTextCutter()
        #expect(cutter.parts(Self.paragraphs).allSatisfy { $0.text.hasPrefix("Paragraph") && $0.openFence == nil })
        cutter = ChatTextCutter()
        let parts = cutter.parts(Self.code)
        #expect(parts[0].openFence == nil)
        #expect(parts.dropFirst().allSatisfy { $0.openFence == "```swift" })
        // The empty lines of the code stay.
        #expect(parts.map(\.text).joined(separator: "\n") == Self.code)
        cutter = ChatTextCutter()
        let after = cutter.parts(Self.code + "\n\n" + Self.paragraphs)
        #expect(after.last?.openFence == nil)
        // A fence of tildes does not end with backticks, and a longer fence needs a longer end.
        for (open, wrong) in [("~~~~", "```"), ("````md", "```"), ("```", "~~~")] {
            cutter = ChatTextCutter()
            let text = "\(open)\n\(wrong)\n" + String(repeating: "x\n\n", count: 4_000)
            #expect(cutter.parts(text).last?.openFence == open)
        }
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

    private func part(_ item: ChatFeedItem) -> ChatTextPart? {
        if case let .text(_, part, _) = item { part } else { nil }
    }

    @Test func eachLongTextOfTheFeedHasSeveralRows() throws {
        var message = ChatMessage(role: .user, text: Self.paragraphs, id: 1)
        message.media = [file("report.pdf")]
        let narration = ChatWork.Item.narration(index: 0, .init(text: Self.paragraphs, afterTools: 0))
        let empty = ChatWork.Item.narration(index: 1, .init(text: " ", afterTools: 0))
        var feed = ChatFeed()
        feed.update(
            state([
                ChatRow(id: "u", content: .user(message)), ChatRow(id: "p", content: .plan(Self.code)),
                ChatRow(id: "w", content: .work(ChatWork(items: [narration, empty], isRunning: false, seconds: nil))),
                ChatRow(id: "a", content: .answer(Self.paragraphs)),
            ]))
        feed.toggle("w")
        #expect(Set(feed.turn.map(\.id)).count == feed.turn.count)
        for id in ["u", "p", "w/narration-0", "a"] {
            let parts = feed.turn.filter { $0.id == id || $0.id.hasPrefix("\(id)#") }.compactMap(part)
            #expect(parts.count > 2)
            #expect(parts.map(\.isFirst) == [true] + parts.dropFirst().map { _ in false })
        }
        #expect(feed.item("w/narration-1") == nil)
        let user = feed.turn.prefix { $0.id.hasPrefix("u") }.compactMap(part)
        #expect(user.map { if case let .user(files) = $0.kind { files.count } else { -1 } }.last == 1)
        #expect(user.dropLast().allSatisfy { $0.kind == .user(files: []) })
        guard case .plan(openFence: "```swift")? = feed.item("p#1").flatMap(part)?.kind else {
            Issue.record("the plan lost its code block")
            return
        }
    }

    @Test func aMessageWithAFileShowsOnlyItsOwnWords() {
        var message = ChatMessage(
            role: .user, text: "<attached_file name=\"notes.md\">\nsecret plan\n</attached_file>\n\nRead this", id: 1)
        message.media = [file("notes.md")]
        var feed = ChatFeed()
        feed.update(state([ChatRow(id: "u", content: .user(message))]))
        #expect(feed.turn.compactMap(part).map(\.text) == ["Read this"])
    }

    private static func block(_ name: String, id: String? = nil) -> String {
        "<attached_file name=\"\(name)\"\(id.map { " id=\"\($0)\"" } ?? "")>\nsecret plan\n</attached_file>"
    }

    private func media(_ name: String, card: String? = nil) -> ChatToolMedia {
        var media = file(name)
        media.card = card
        return media
    }

    /// An old message has the block of a file and no stored file. Each file has its name in the row one time.
    @Test func aFileThatIsOnlyInTheTextStillHasItsName() {
        func names(_ text: String, _ stored: [ChatToolMedia]) -> [String] {
            var message = ChatMessage(role: .user, text: text, id: 1)
            message.media = stored
            var feed = ChatFeed()
            feed.update(state([ChatRow(id: "u", content: .user(message))]))
            let parts = feed.turn.compactMap(part)
            #expect(parts.allSatisfy { !$0.text.contains("secret") && !$0.text.contains("attached_file") })
            guard let last = parts.last, case let .user(files) = last.kind else { return [] }
            for file in files { #expect(last.spoken(author: "You").contains(file.shownName)) }
            return files.map(\.shownName)
        }
        let (a, b) = (Self.block("a.md"), Self.block("b.md", id: "1"))
        #expect(names("Read it\n\n\(a)", []) == ["a.md"])
        #expect(names(a, []) == ["a.md"])
        #expect(names("\(a)\n\n\(b)", []) == ["a.md", "b.md"])
        // The stored file of a block: by its card, or by its name when it has none.
        #expect(names(b, [media("stored name.md", card: "1")]) == ["stored name.md"])
        #expect(names("\(a)\n\n\(b)", [media("a.md"), media("b.md", card: "1")]) == ["a.md", "b.md"])
        #expect(names(Self.block("a_b.md"), [media("a\"b.md")]) == ["a\"b.md"])
        // One stored file stands for one block, and a file of another block for none.
        #expect(names("\(a)\n\n\(a)", [media("a.md")]) == ["a.md", "a.md"])
        #expect(names(a, [media("a.md", card: "9")]) == ["a.md", "a.md"])
        #expect(names(b, [media("photo.jpg")]) == ["photo.jpg", "b.md"])
        #expect(names("No file", [media("photo.jpg")]) == ["photo.jpg"])
        #expect(names(Self.block(""), []) == ["document"])
    }

    @Test func theAnchorOfOlderMessagesIsThePartOfALongText() {
        var feed = ChatFeed()
        let long = ChatRow(id: "b", content: .answer(Self.paragraphs))
        feed.update(state([long]))
        let ids = feed.turn.map(\.id)
        var next = state([ChatRow(id: "a", content: .answer(Self.paragraphs)), long])
        next.olderAnchor = "b"
        feed.update(next)
        #expect(feed.olderAnchor == "b")
        // Each row that can hold the place is still there.
        #expect(feed.turn.map(\.id).suffix(ids.count) == ids[...])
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

    /// The cost of an answer of 100 KB that streams. Run it with `-c release` for numbers.
    @Test func aStreamedAnswerChangesOnlyItsLastRows() {
        let text = String(Self.paragraphs.prefix(100_000))
        var feed = ChatFeed()
        var before: [ChatFeedItem] = []
        var (updates, built, bytes, largest) = (0, 0, 0, 0)
        var time = Duration.zero
        var end = text.startIndex
        while end < text.endIndex {
            end = text.index(end, offsetBy: 40, limitedBy: text.endIndex) ?? text.endIndex
            let next = state([ChatRow(id: "a", content: .answer(String(text[..<end])))])
            time += ContinuousClock().measure { feed.update(next) }
            let old = Set(before.map(\.id))
            let changed = zip(feed.turn, before).filter { $0 != $1 }.map(\.0)
                + feed.turn.filter { !old.contains($0.id) }
            #expect(changed.count <= 2)
            let size = changed.reduce(0) { $0 + (part($1)?.text.utf8.count ?? 0) }
            (updates, built, bytes) = (updates + 1, built + changed.count, bytes + size)
            largest = max(largest, size)
            before = feed.turn
        }
        #expect(largest <= 2 * ChatTextCutter.largest)
        #expect(feed.turn.count > 20)
        print("100 KB in \(updates) pieces: \(time / updates) for each, \(feed.turn.count) rows, "
            + "\(built) row changes, \(bytes / updates) bytes laid out for each piece, most \(largest)")
    }
}
