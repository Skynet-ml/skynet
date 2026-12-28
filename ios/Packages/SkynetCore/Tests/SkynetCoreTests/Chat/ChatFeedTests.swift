import Foundation
import Testing

@testable import SkynetCore

@MainActor
@Suite struct ChatFeedTests {
    private func state(earlier: [ChatRow] = [], turn: [ChatRow]) -> ChatModel.State {
        var state = ChatModel.State()
        (state.earlierRows, state.turnRows) = (earlier, turn)
        return state
    }

    private func rows(_ name: String) throws -> [ChatRow] {
        let page = try #require(ChatPage(StoredChats.json(name)))
        return ChatRowBuilder().rows(page.messages, keys: ChatKeys().keys(page.messages), isNewest: true)
    }

    private func call(_ tool: String, kind: String? = nil, _ arguments: [String: ChatJSON] = [:]) -> ChatToolRow {
        var call = ChatToolCall(id: "a", tool: tool, status: .done)
        (call.kind, call.arguments) = (kind, arguments)
        return ChatToolRow(call: call, awaitsApproval: false, children: [])
    }

    @Test func theWorkOpensAndFolds() throws {
        var feed = ChatFeed<FakeMarkdown>()
        feed.update(state(turn: try rows("subagents")))
        #expect(feed.turn.map(\.id) == ["m101/user", "m102/work", "m102/answer"])
        feed.toggle("m102/work")
        #expect(
            feed.turn.map(\.id).dropFirst().prefix(4) == [
                "m102/work", "m102/work/tool-s1", "m102/work/tool-s1/tool-s1a", "m102/work/tool-s2",
            ])
        guard case let .step(_, _, depth) = feed.turn[3] else { Issue.record("no step"); return }
        #expect(depth == 1)
        #expect(Set(feed.turn.map(\.id)).count == feed.turn.count)
        #expect(feed.item("m102/work/tool-s2")?.id == "m102/work/tool-s2")
        // Work that is open stays open when the turn goes to the earlier ones.
        feed.update(state(earlier: try rows("subagents"), turn: []))
        #expect(feed.earlier.count == 9)
        feed.toggle("m102/work")
        #expect(feed.earlier.count == 3)
    }

    @Test func theAnchorIsTheFirstRowOnTheScreen() {
        func answer(_ id: String) -> ChatRow { ChatRow(id: id, content: .answer(id)) }
        let hidden = ChatRow(id: "steps", content: .startSteps([]))
        var feed = ChatFeed<FakeMarkdown>()
        feed.update(state(earlier: [hidden, answer("b")], turn: [answer("c")]))
        #expect(feed.earlier.map(\.id) == ["b"])
        var next = state(earlier: [answer("a"), hidden, answer("b")], turn: [answer("c")])
        next.olderAnchor = "steps"
        feed.update(next)
        #expect(feed.olderAnchor == "b")
        next.turnRows = [answer("c"), answer("d")]
        feed.update(next)
        #expect(feed.olderAnchor == "b")
    }

    @Test func onlyAMoveUpLeavesTheEnd() {
        var end = ChatEndTracker()
        func move(_ offset: Double, content: Double, screen: Double = 100) -> Bool {
            end.move(.init(offset: offset, screen: screen, content: content))
        }
        // The list begins at its top, below the bar, and then goes to its end.
        #expect(!move(-90, content: 1000))
        #expect(end.isAtEnd)
        #expect(!move(900, content: 1000))
        // The answer grows, and then the list follows it.
        #expect(!move(900, content: 1300))
        #expect(!move(1200, content: 1300))
        #expect(end.isAtEnd)
        // The keyboard takes a part of the screen.
        #expect(move(1200, content: 1300, screen: 40) == false)
        #expect(move(1100, content: 1300, screen: 80))
        #expect(end.isAtEnd)
        _ = move(1200, content: 1300)
        // A small move is still at the end.
        #expect(!move(1190, content: 1300))
        #expect(end.isAtEnd)
        #expect(!move(1000, content: 1300))
        #expect(!end.isAtEnd)
        // More text, the keyboard, and a move down that does not reach the end.
        #expect(!move(1000, content: 1600))
        #expect(!move(1000, content: 1600, screen: 60))
        #expect(!move(1300, content: 1600, screen: 60))
        #expect(!end.isAtEnd)
        _ = move(1490, content: 1600)
        #expect(end.isAtEnd)
        _ = move(0, content: 1600)
        #expect(!end.isAtEnd)
        end.showEnd()
        #expect(end.isAtEnd)
    }

    typealias Place = ChatPlaceAnchor.Row

    nonisolated static let places: [([Place], String)] = [
        // Below "Show older messages", which was 60 points high.
        ([Place(id: "a", top: 60, height: 80), Place(id: "b", top: 140, height: 300)], "a"),
        // The first row is partly above the screen.
        ([Place(id: "a", top: -30, height: 80), Place(id: "b", top: 50, height: 300)], "b"),
        // The top of a high row is on the screen, and the row ends below it.
        ([Place(id: "a", top: 60, height: 900)], "a"),
        // One row fills the screen.
        ([Place(id: "a", top: -400, height: 40), Place(id: "b", top: -360, height: 2000)], "b"),
        // Two rows, both cut. The part of the second one is nearer to 0...1.
        ([Place(id: "a", top: -500, height: 700), Place(id: "b", top: 200, height: 800)], "b"),
        // A row as high as the screen cannot hold a place.
        ([Place(id: "a", top: 20, height: 600), Place(id: "b", top: -10, height: 30)], "b"),
    ]

    @Test(arguments: places)
    func theRowsKeepTheirPlaceWhenOlderMessagesCome(rows: [Place], id: String) throws {
        let screen = 600.0
        let anchor = try #require(ChatPlaceAnchor(rows: rows, screen: screen))
        #expect(anchor.id == id)
        let row = try #require(rows.first { $0.id == id })
        // The rule of `scrollTo`: the point of the row lies on the point of the screen.
        let top = anchor.y * screen - anchor.y * row.height
        #expect(abs(top - row.top) < 0.001)
    }

    @Test func noVisibleRowHoldsNoPlace() {
        #expect(ChatPlaceAnchor(rows: [], screen: 600) == nil)
        #expect(ChatPlaceAnchor(rows: [Place(id: "a", top: -90, height: 80)], screen: 600) == nil)
        #expect(ChatPlaceAnchor(rows: [Place(id: "a", top: 600, height: 80)], screen: 600) == nil)
    }

    /// Text that streams must not build the steps again.
    @Test func theWorkIsBuiltOnlyWhenItChanges() {
        let memo = ChatWorkMemo()
        var message = ChatMessage(role: .assistant, text: "")
        message.tools = [ChatToolCall(id: "a", tool: "t", status: .running)]
        var count = 0
        func read(_ approvals: Set<String> = []) {
            _ = memo.items(message, [], approvals) {
                count += 1
                return []
            }
        }
        read()
        message.text = "more"
        read()
        #expect(count == 1)
        message.tools[0].output = "x"
        read()
        #expect(count == 2)
        read(["a"])
        #expect(count == 3)
    }

    @Test func aToolHasWordsOrItsOwnName() {
        #expect(call("read_repo_file").kind == .read)
        #expect(call("Read", kind: "file_read").kind == .read)
        #expect(call("x_new").kind == nil)
        #expect(call("sh", ["cmd": .string("npm test\nmore")]).target == "npm test")
        #expect(call("sh", ["budget": .integer(1)]).target == nil)
        #expect(call("sh", ["path": .string(String(repeating: "a", count: 300))]).target?.count == 81)
    }

    @Test func theStartOfTheSandboxIsOneLine() {
        func step(_ id: String, _ state: String) -> ChatStartStep {
            var fields = ChatFields(["id": .string(id), "state": .string(state)])
            return ChatStartStep(&fields)!
        }
        #expect(ChatStart([step("repository", "done"), step("agent", "done")]) == nil)
        let runs = ChatStart([step("repository", "done"), step("setup", "active"), step("agent", "waiting")])
        #expect(runs?.textKey == "mobile.chat.start.setup")
        #expect(runs?.hasFailed == false)
        #expect(ChatStart([step("sandbox", "failed")])?.hasFailed == true)
        #expect(ChatStart([step("agent", "done"), step("traffic", "active")])?.hasFailed == true)
    }

    /// The server sends its own notices with no text. A kind of a newer server stays out.
    @Test func aNoticeWithNoTextHasTheWordsOfItsKind() throws {
        var chat = ChatTranscript()
        chat.startTurn("Hi")
        for kind in ["session_restarted", "x_new", "approval_ended"] {
            let data = #"{"level":"info","kind":"\#(kind)","message":"","retry_in_s":null}"#
            chat.apply(try #require(ChatFrame(id: nil, event: "provider_notice", data: data)).event)
        }
        #expect(
            chat.messages.flatMap(\.notices).map(\.textKey) == [
                "mobile.chat.notice.session_restarted", "mobile.chat.notice.approval_ended",
            ])
    }

    @Test func aFailedTurnNamesItsReasonAndNoPrice() {
        #expect(ChatEnding.failed(code: "billing.insufficient_funds").textKey == "mobile.chat.end.balance")
        #expect(ChatEnding.failed(code: "x_new").textKey == "mobile.chat.end.failed")
        #expect(ChatEnding.failed(code: nil).retry == .send)
        #expect(ChatEnding.lost.retry == .load)
        #expect(ChatEnding.cut.retry == nil)
    }

    @Test func aResultNamesItsLanguage() {
        func language(_ row: ChatToolRow, _ result: ChatJSON) -> String {
            var call = row.call
            call.result = result
            return ChatToolRow(call: call, awaitsApproval: false, children: []).resultLanguage
        }
        let read = call("read_file", ["path": .string("src/App.SWIFT")])
        #expect(language(read, .string("let a = 1")) == "swift")
        #expect(language(read, .object(["a": .integer(1)])) == "json")
        #expect(language(read, .null) == "swift")
        #expect(language(call("exec_command", ["cmd": .string("cat a.py")]), .string("x")) == "")
    }

    /// The word is also the title of the result, so a word that is no language must not show.
    @Test(arguments: [
        ("https://example.com", ""), ("https://example.com/", ""), ("https://github.com?tab=a.py", ""),
        ("https://example.com/data/v1.2/items.json", "json"), ("https://example.com/a.py?file=b.js&x=1#c.css", "py"),
        ("https://example.com/page?file=b.js", ""), ("https://example.com/page#b.js", ""),
        ("https://example.com/docs.v2/page", ""), ("https://x.io/%D7%A9.ts", "ts"),
        ("https://user@example.com:8080/a.go", "go"), ("HTTP://EXAMPLE.PY", ""),
        (".github/workflows", ""), (".github/ci.yml", "yml"), ("a.py/README", ""), (".env", ""), ("a/.py", ""),
        ("Makefile", ""), ("src/main", ""), ("dir/", ""), ("a.py/", ""), ("", ""), ("a.", ""),
        ("docs/v1.2", ""), ("v1.2", ""), ("notes.com", ""), ("a.b/c d", ""), ("archive.tar.gz", ""),
        ("my file.SWIFT", "swift"), ("a#b.rs", "rs"), ("C:\\src\\a.py", "py"), ("lib.min.js", "js"),
        (String(repeating: "long/", count: 40) + "a.py", "py"),
    ])
    func onlyTheEndingOfAFileIsALanguage(_ target: String, _ language: String) {
        var read = call("read_file", ["path": .string(target)]).call
        read.result = .string("x")
        #expect(ChatToolRow(call: read, awaitsApproval: false, children: []).resultLanguage == language)
    }

    /// A tool often gives JSON as one line of text. The numbers and the order stay as they are.
    @Test func jsonOnOneLineGetsLines() {
        func read(_ text: String) -> ChatToolRow {
            var call = call("x_tool").call
            call.result = .string(text)
            return ChatToolRow(call: call, awaitsApproval: false, children: [])
        }
        let row = read(#" {"z":[1,2.50,12345678901234567890],"a":{},"b": "x, {\"y\": [1]} \\","c":[ ]} "#)
        #expect(
            row.result == #"""
                {
                  "z": [
                    1,
                    2.50,
                    12345678901234567890
                  ],
                  "a": {},
                  "b": "x, {\"y\": [1]} \\",
                  "c": []
                }
                """#)
        #expect(row.resultLanguage == "json")
        for text in ["[draft] done", "{\n\"a\": 1}", "{\"a\":", "12", "plain", "[1] [2]", ""] {
            #expect(read(text).result == text)
            #expect(read(text).resultLanguage == "")
        }
        let large = "[" + String(repeating: "1,", count: 60_000) + "1]"
        #expect(read(large).result == large)
    }

    @Test func aLongResultShowsItsStart() {
        #expect(!ChatShownText("short").isCut)
        let long = ChatShownText(String(repeating: "é", count: ChatShownText.limit + 1))
        #expect(long.isCut)
        #expect(long.text.count == ChatShownText.limit)
        #expect(!ChatShownText(String(repeating: "é", count: ChatShownText.limit)).isCut)
    }

    @Test func aThoughtHasAHeadline() {
        #expect(ChatMessage.Part(text: "\n**Read the code**\nThen more", afterTools: 0).headline == "Read the code")
        #expect(ChatMessage.Part(text: " ", afterTools: 0).headline == nil)
    }

    @Test func aDurationHasTwoUnits() {
        #expect(chatDuration(125.9, locale: Locale(identifier: "en")) == "2 min, 5 sec")
        #expect(chatDuration(-3, locale: Locale(identifier: "en")) == "0 sec")
    }

    @Test func theListSaysWhatItShows() {
        var state = ChatListModel.State()
        #expect(state.content == .loading)
        state.phase = .ready
        #expect(state.content == .empty)
        state.search = "a"
        #expect(state.content == .noMatch)
        state.isLoading = true
        #expect(state.content == .loading)
        (state.phase, state.isLoading) = (.failed(.unreachable), false)
        #expect(state.content == .failed(.unreachable))
        #expect(state.staleTextKey == nil)
        (state.phase, state.failure) = (.ready, .refused(status: 500, code: nil))
        #expect(state.staleTextKey == "errors.server")
        state.isOffline = true
        #expect(state.staleTextKey == "errors.network")
        // The shell's banner says it already.
        state.hasNetwork = false
        #expect(state.staleTextKey == nil)
    }
}
