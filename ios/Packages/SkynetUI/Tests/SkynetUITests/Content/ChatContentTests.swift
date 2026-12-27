import Foundation
import Testing

@testable import SkynetCore
@testable import SkynetUI

// The app has the same lines in ios/Features/Chat/ChatStores.swift, because SkynetUI does not know SkynetCore.
extension MarkdownDocument: ChatMarkdownDocument {}
extension MarkdownDocument.Section: ChatMarkdownSection {}

/// The rows of a chat with the document that the app uses, from the events of the server to the blocks.
@MainActor
@Suite struct ChatContentTests {
    typealias Feed = ChatFeed<MarkdownDocument>

    /// Answers with one stored chat, and gives the events of its turn.
    private struct Source: ChatSource {
        let page: ChatPage
        var updates: [ChatUpdate] = []

        func load(limit: Int, before: Int?) async throws -> ChatPage { page }

        func follow(
            turnID: String, after place: String?, replayUntil: Int
        ) -> AsyncThrowingStream<ChatUpdate, any Error> {
            AsyncThrowingStream { events in for update in updates { events.yield(update) } }
        }
    }

    private static let unit = """
        ## Plan \u{5E9}\u{5DC}\u{5D5}\u{5DD}

        See **the rule** and `run()`, then [the page](https://example.com/a).
        It goes on in *this* line.

        - one with ~~old~~ text
          - inner
        - [x] two
        3. three

        | Name | Value |
        | --- | ---: |
        | a | 1 |
        | b | 2 |

        ```swift
        let a = 1

        | no | table |
        ```

        > A quote
        > goes on.

        ---


        """

    private func patch(_ chunk: String, replace: Int = 0, _ id: Int) -> ChatUpdate {
        let data = try! JSONEncoder().encode(["chunk": chunk])
        var text = String(decoding: data, as: UTF8.self)
        if replace > 0 { text = text.dropLast() + ",\"replace\":\(replace)}" }
        return .frame(ChatFrame(id: id, event: "message_patch", data: text)!)
    }

    private func page(_ text: String? = nil, turnID: String? = nil) -> ChatPage {
        var messages = [ChatMessage(role: .user, text: "Go", id: 1)]
        if let text {
            var answer = ChatMessage(role: .assistant, text: text, id: 2)
            answer.model = "m"
            messages.append(answer)
        }
        return ChatPage(id: "c", version: "1", turnID: turnID, messages: messages)
    }

    /// Runs a chat to the end of its updates. `see` gets each state.
    private func run(_ source: Source, see: @escaping (ChatModel.State) -> Void) async {
        let model = ChatModel(source: source)
        var isReady = source.updates.isEmpty
        let count = source.updates.count
        var seen = 0
        model.onChange = {
            see($0)
            if $0.phase == .ready { isReady = true }
            seen += 1
        }
        model.start()
        for _ in 0..<200_000 where !(isReady && seen >= count) { await Task.yield() }
        for _ in 0..<50 { await Task.yield() }
        model.stop()
    }

    private func blocks(_ items: [Feed.Item]) -> [MarkdownBlock] {
        items.compactMap { if case let .markdown(_, block) = $0 { block.block } else { nil } }
    }

    /// The rows are the blocks of the whole text: none is lost, none shows two times, and no cut goes through one.
    @Test(arguments: [1, 5, 64])
    func aStreamedAnswerHasTheBlocksOfItsText(step: Int) async {
        let text = Self.unit + Self.unit
        var updates: [ChatUpdate] = []
        var rest = text[...]
        while !rest.isEmpty {
            updates.append(patch(String(rest.prefix(step)), updates.count + 1))
            rest = rest.dropFirst(step)
        }
        var feed = Feed()
        var most = 0
        await run(Source(page: page(turnID: "t"), updates: updates)) { state in
            feed.update(state)
            #expect(Set(feed.turn.map(\.id)).count == feed.turn.count)
            most = max(most, feed.turn.count)
        }
        var live = MarkdownDocument()
        live.append(text)
        #expect(blocks(feed.turn) == live.blocks)
        #expect(most > 15)

        var stored = Feed()
        await run(Source(page: page(text))) { stored.update($0) }
        #expect(blocks(stored.turn) == MarkdownDocument(text).blocks)
        #expect(stored.turn.filter(\.isContinuation).count == live.blocks.count - 1)
    }

    /// The server takes text back in the middle of a table and of a code block, and it sends the turn again.
    @Test func aCorrectedAndARepeatedAnswerHaveTheRightBlocks() async {
        let half = String(Self.unit.prefix(Self.unit.count / 2))
        let updates = [
            patch(half, 1), patch("| x | y |\n```", 2), patch("**new**", replace: 13, 3), patch("\n\nEnd", 4),
            .restarted, patch(Self.unit, 1), patch("Again", 2),
        ]
        var feed = Feed()
        var seen: [[MarkdownBlock]] = []
        await run(Source(page: page(turnID: "t"), updates: updates)) {
            feed.update($0)
            seen.append(blocks(feed.turn))
        }
        for text in [half + "**new**", half + "**new**\n\nEnd", Self.unit, Self.unit + "Again"] {
            var document = MarkdownDocument()
            document.append(text)
            #expect(seen.contains(document.blocks))
        }
        var last = MarkdownDocument()
        last.append(Self.unit + "Again")
        #expect(seen.last == last.blocks)
    }

    /// A long code block, table and list keep their form in each row.
    @Test func aLongAnswerKeepsItsFormInEachRow() async {
        let code = "```swift\n" + String(repeating: "let value = 1\n\n", count: 6_000) + "```\n\n"
        let table = "| a | b |\n| - | - |\n" + String(repeating: "| 1 | 2 |\n", count: 900) + "\n"
        let list = String(repeating: "- item\n", count: 300)
        var feed = Feed()
        await run(Source(page: page(code + table + list))) { feed.update($0) }
        let blocks = blocks(feed.turn)
        #expect(blocks == MarkdownDocument(code + table + list).blocks)
        guard case .code(let first)? = blocks.first?.content else { Issue.record("no code"); return }
        #expect(first.language == "swift")
        let rows = blocks.reduce(0) { count, block in
            if case .table(let table) = block.content { count + table.rows.count } else { count }
        }
        #expect(rows == 900)
        let items = blocks.count { if case .listItem = $0.content { true } else { false } }
        #expect(items == 300)
    }

    // MARK: Changed files

    private func change(_ fields: String) throws -> ChatFileChange {
        let page = """
            {"id": "c", "messages": [{"role": "assistant", "tool_calls": [
            {"id": "a", "tool": "edit", "payload": {"changes": [\(fields)]}}]}]}
            """
        return try #require(ChatPage(JSONDecoder().decode(ChatJSON.self, from: Data(page.utf8)))?.messages.first?.tools.first?.changes.first)
    }

    @Test(arguments: [
        // Claude Code, Codex and a program that gives only the hunks.
        (##"{"path":"/r/a.py","change":"modify","diff":"--- a//r/a.py\n+++ b//r/a.py\n@@ -1,1 +1,1 @@\n-1\n+2\n"}"##,
         "/r/a.py", DiffFile.Status.modified, 1, 1),
        (##"{"path":"b c.py","change":"add","diff":"diff --git \"a/b c.py\" \"b/b c.py\"\nnew file mode 100644\n--- /dev/null\n+++ \"b/b c.py\"\n@@ -0,0 +1,1 @@\n+2\n"}"##,
         "b c.py", .added, 1, 0),
        (##"{"path":"a.py","change":"modify","diff":"@@ -1,1 +1,1 @@\n-1\n+2\n"}"##, "a.py", .modified, 1, 1),
        (##"{"path":"new.py","change":"move","oldPath":"old.py","diff":"@@ -1,1 +1,1 @@\n-1\n+2\n"}"##,
         "new.py", .renamed, 1, 1),
        // No text at all.
        (##"{"path":"a.py","change":"add"}"##, "a.py", .added, 0, 0),
        (##"{"path":"a.py","change":"delete","diff":""}"##, "a.py", .deleted, 0, 0),
        (##"{"path":"new.py","change":"copy","oldPath":"old.py"}"##, "new.py", .copied, 0, 0),
        (##"{"path":"new.py","change":"move","oldPath":"old.py"}"##, "new.py", .renamed, 0, 0),
        (##"{"path":"a.py","change":"modify"}"##, "a.py", .modified, 0, 0),
    ])
    func aChangedFileIsOneFileOfADiff(
        _ json: String, path: String, status: DiffFile.Status, added: Int, deleted: Int
    ) throws {
        let patch = ChatPatch(try change(json))
        let files = UnifiedDiff(patch.unified).files
        #expect(files.map(\.path) == [path])
        #expect(files.map(\.status) == [status])
        #expect(files.map(\.addedCount) == [added])
        #expect(files.map(\.deletedCount) == [deleted])
        if status == .renamed || status == .copied { #expect(files.first?.oldPath == "old.py") }
        #expect(patch.raw == nil)
    }

    @Test func aChangeInAnotherFormStaysAsWritten() throws {
        let patch = ChatPatch(try change(##"{"path":"a.py","change":"modify","diff":"-1\n+2\n"}"##))
        #expect(UnifiedDiff(patch.unified).files.map(\.path) == ["a.py"])
        #expect(patch.raw == "-1\n+2\n")
    }

    /// One line of a megabyte, as in a minified file: the diff has it in pages, and each line has a limit.
    @Test func aChangeOfAMinifiedFileIsNoHugeView() throws {
        let long = String(repeating: "let a=1;", count: 125_000)
        for (diff, isRaw) in [("@@ -1,1 +1,1 @@\\n-\(long)\\n+\(long)\\n", false), (long, true)] {
            let patch = ChatPatch(try change(#"{"path":"a.min.js","change":"modify","diff":"\#(diff)"}"#))
            let file = try #require(UnifiedDiff(patch.unified).files.first)
            for case .line(let line) in file.rows { #expect(line.shownText.count < 4_100) }
            #expect(file.rows.count == (isRaw ? 0 : 3))
            #expect((patch.raw == long) == isRaw)
            let code = CodeText(language: "diff", text: patch.raw ?? "")
            #expect(code.chunks.allSatisfy { $0.utf8.count <= CodeText.longestChunkBytes + CodeText.lineBytes })
        }
    }

    @Test func aCodeBlockKnowsEachLanguageOfAResult() {
        for ending in ChatToolRow.languageEndings { #expect(CodeLanguage.named(ending) != nil, "\(ending)") }
    }

    // MARK: The cost

    private func answer(bytes: Int) -> String {
        String(String(repeating: Self.unit, count: bytes / Self.unit.utf8.count + 1).utf8.prefix(bytes)) ?? ""
    }

    private func state(_ page: ChatPage, _ updates: [ChatUpdate] = []) async -> [ChatModel.State] {
        var states: [ChatModel.State] = []
        await run(Source(page: page, updates: updates)) { states.append($0) }
        return states
    }

    /// Run it with `-c release` for numbers: then the answer has 100 KB. The checks are about the work and not
    /// about the time.
    @Test func aStreamedAnswerChangesOnlyItsLastRows() async {
        #if DEBUG
        let text = answer(bytes: 20_000)
        #else
        let text = answer(bytes: 100_000)
        #endif
        var updates: [ChatUpdate] = []
        var rest = text[...]
        while !rest.isEmpty {
            updates.append(patch(String(rest.prefix(40)), updates.count + 1))
            rest = rest.dropFirst(40)
        }
        let states = await state(page(turnID: "t"), updates)
        var feed = Feed()
        var (time, compare, longest) = (Duration.zero, Duration.zero, Duration.zero)
        var before: [Feed.Item] = []
        var (changed, most) = (0, 0)
        for state in states {
            let update = ContinuousClock().measure { feed.update(state) }
            var isSame = false
            compare += ContinuousClock().measure { isSame = feed.turn == before }
            (time, longest) = (time + update, max(longest, update))
            guard !isSame else { continue }
            let count = feed.turn.count - zip(feed.turn, before).prefix { $0 == $1 }.count
            (changed, most) = (changed + count, max(most, count))
            before = feed.turn
        }
        #expect(feed.turn.count > 500)
        #expect(most <= 16)
        print("\(text.utf8.count) bytes in \(updates.count) pieces: update \(time / states.count), longest \(longest), "
            + "compare \(compare / states.count), \(feed.turn.count) rows, \(changed) row changes, most \(most)")
    }

    /// What the sheet does when it opens the read of a minified file.
    @Test func oneLineOfAMegabyteOpensAtOnce() {
        let text = String(repeating: "let a=1;", count: 125_000)
        var code = CodeText(language: "", text: "")
        let read = ContinuousClock().measure { code = CodeText(language: "js", text: text) }
        let cache = CodeTokenCache()
        var shown: [[CodeToken]] = []
        let count = code.chunkCount(parts: 1)
        let color = ContinuousClock().measure { shown = cache.tokens(for: code.chunks.prefix(count), language: "js") }
        #expect(shown.count <= 4)
        print("1 MB in one line: read \(read), colors of the first part \(color), \(code.chunks.count) chunks")
    }

    @Test func aChatOf500MessagesIsReadOneTime() async throws {
        var messages: [ChatMessage] = []
        for index in 0..<250 {
            messages.append(ChatMessage(role: .user, text: "Question \(index)", id: 2 * index + 1))
            var reply = ChatMessage(role: .assistant, text: answer(bytes: 2_000), id: 2 * index + 2)
            reply.model = "m"
            messages.append(reply)
        }
        let states = await state(ChatPage(id: "c", version: "1", messages: messages))
        let whole = try #require(states.last)
        var feed = Feed()
        let first = ContinuousClock().measure { feed.update(whole) }
        let rows = feed.earlier
        // The next turn begins: only its own rows are new.
        let live = await state(
            ChatPage(
                id: "c", version: "1", turnID: "t",
                messages: messages + [ChatMessage(role: .user, text: "Go", id: 501)]),
            [patch("Hello", 1), patch(" you", 2)])
        let next = ContinuousClock().measure { feed.update(live[live.count - 2]) }
        let piece = ContinuousClock().measure { feed.update(live[live.count - 1]) }
        let fold = ContinuousClock().measure { feed.toggle("none") }
        #expect(Array(feed.earlier.prefix(rows.count)) == rows)
        print("500 messages: first \(first), next turn \(next), one piece \(piece), a fold \(fold), "
            + "\(feed.earlier.count) rows")
    }
}
