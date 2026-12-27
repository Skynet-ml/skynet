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
        var feed = ChatFeed()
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
        var feed = ChatFeed()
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

    @Test func aFailedTurnNamesItsReasonAndNoPrice() {
        #expect(ChatEnding.failed(code: "billing.insufficient_funds").textKey == "mobile.chat.end.balance")
        #expect(ChatEnding.failed(code: "x_new").textKey == "mobile.chat.end.failed")
        #expect(ChatEnding.failed(code: nil).retry == .send)
        #expect(ChatEnding.lost.retry == .load)
        #expect(ChatEnding.cut.retry == nil)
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
