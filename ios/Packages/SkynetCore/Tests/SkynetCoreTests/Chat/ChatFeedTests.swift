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

    /// The numbers of a real chat: 100 high on the screen.
    @Test func onlyAMoveUpLeavesTheEnd() {
        var end = ChatEndTracker()
        end.move(.init(offset: 900, distance: 0))
        // The answer grows, and then the list follows it.
        end.move(.init(offset: 900, distance: 300))
        #expect(end.isAtEnd)
        end.move(.init(offset: 1200, distance: 0))
        #expect(end.isAtEnd)
        end.move(.init(offset: 1190, distance: 10))
        #expect(end.isAtEnd)
        end.move(.init(offset: 1000, distance: 200))
        #expect(!end.isAtEnd)
        // More text, and a move down that does not reach the end.
        end.move(.init(offset: 1000, distance: 500))
        end.move(.init(offset: 1300, distance: 200))
        #expect(!end.isAtEnd)
        end.move(.init(offset: 1490, distance: 10))
        #expect(end.isAtEnd)
        end.move(.init(offset: 0, distance: 1500))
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
        #expect(call("sh", ["path": .string(String(repeating: "a", count: 300))]).target?.count == 201)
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
        #expect(state.notUpToDate == nil)
        (state.phase, state.failure) = (.ready, .refused(status: 500, code: nil))
        #expect(state.notUpToDate?.textKey == "errors.server")
        #expect(state.notUpToDate?.offersRetry == true)
        state.isOffline = true
        #expect(state.notUpToDate?.offersRetry == false)
    }
}
