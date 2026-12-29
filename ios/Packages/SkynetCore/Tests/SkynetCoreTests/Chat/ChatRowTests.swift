import Foundation
import Testing

@testable import SkynetCore

@Suite struct ChatRowTests {
    private func rows(_ name: String) throws -> [ChatRow] {
        let page = try #require(ChatPage(StoredChats.json(name)))
        return ChatRowBuilder().rows(page.messages, keys: ChatKeys().keys(page.messages), isNewest: true)
    }

    private func work(_ rows: [ChatRow]) -> [ChatWork] {
        rows.compactMap { if case let .work(work) = $0.content { work } else { nil } }
    }

    private func endings(_ rows: [ChatRow]) -> [ChatEnding] {
        rows.compactMap { if case let .ending(ending) = $0.content { ending } else { nil } }
    }

    @Test func theWorkOfATurnIsOneRowInItsOrder() throws {
        let rows = try rows("thinking")
        #expect(rows.map(\.id) == ["m101/user", "m102/work", "m102/answer"])
        let work = try #require(work(rows).first)
        #expect(work.items.map(\.id) == ["thinking-0", "tool-a1", "thinking-1"])
        #expect(work.seconds == 4.2)
        #expect(!work.isRunning)
    }

    /// A person can report only an answer that the server stored.
    @Test func onlyAStoredAnswerHasItsMessage() throws {
        #expect(try rows("thinking").map(\.messageID) == [nil, nil, 102])
        let live = ChatMessage(role: .assistant, text: "Hi")
        #expect(ChatRowBuilder().rows([live], keys: ["a"], isNewest: true).first?.messageID == nil)
    }

    @Test func theCallsOfASubagentLieInItsRow() throws {
        let work = try #require(work(try rows("subagents")).first)
        let tools = work.items.compactMap { if case let .tool(row) = $0 { row } else { nil } }
        #expect(tools.map(\.id) == ["s1", "s2", "s3", "s4", "s5"])
        #expect(tools[0].children.map(\.id) == ["s1a"])
        #expect(tools.map(\.state) == [.done, .done, .stopped, .failed, .failed])
    }

    @Test func aSteerStaysBetweenTheTwoPartsOfTheAnswer() throws {
        let rows = try rows("steer")
        #expect(
            rows.map(\.id) == [
                "m101/user", "m103/work", "m103/answer", "m102/user", "m104/work", "m104/answer",
            ])
        #expect(endings(rows).isEmpty)
    }

    @Test(arguments: ["cut", "stop", "error"])
    func aCutAnswerSaysSo(_ name: String) throws {
        #expect(endings(try rows(name)) == [.cut])
    }

    @Test func aMessageWithNoAnswerSaysSo() {
        let messages = [ChatMessage(role: .user, text: "Hi", id: 1), ChatMessage(role: .user, text: "Hi?", id: 2)]
        let rows = ChatRowBuilder().rows(messages, keys: ["a", "b"], isNewest: true)
        #expect(rows.map(\.id) == ["a/user", "a/ending", "b/user", "b/ending"])
    }

    @Test func aMessageThatSkynetWroteIsNotShown() {
        let wake = ChatMessage(role: .user, text: "[The background work finished; I typed nothing.]", id: 1)
        #expect(ChatRowBuilder().rows([wake], keys: ["a"], isNewest: true).isEmpty)
    }

    private func turn(_ model: String?, served: String? = nil, text: String = "Hi") -> [ChatMessage] {
        var answer = ChatMessage(role: .assistant, text: "Yes")
        (answer.model, answer.servedModel) = (model, served)
        return [ChatMessage(role: .user, text: text), answer]
    }

    @Test func anotherModelHasALineBeforeItsMessage() {
        let messages = turn("a/one") + turn(nil) + turn("a/one") + turn(nil, served: "two") + turn("two")
        let changes = ChatModelChange.all(messages)
        #expect(changes == [6: ChatModelChange(from: "a/one", to: "two")])
        let rows = ChatRowBuilder(modelChanges: changes)
            .rows(messages, keys: messages.indices.map(String.init), isNewest: true)
        let place = rows.firstIndex { $0.id == "6/model" }
        #expect(place.map { rows[$0 + 1].id } == "6/user")
    }

    @Test func aChangeOnAHiddenMessageWaitsForTheNextShownOne() {
        let wake = "[The background work finished; I typed nothing.]"
        #expect(
            ChatModelChange.all(turn("one") + turn("two", text: wake) + turn("three"))
                == [4: ChatModelChange(from: "one", to: "three")])
        #expect(ChatModelChange.all(turn("one") + turn("two", text: wake) + turn("one")).isEmpty)
    }

    @Test func aToolRowHasItsInputResultAndState() {
        var call = ChatToolCall(id: "a", tool: "mcp__x_docs__find_page", status: .running)
        func row(awaits: Bool = false) -> ChatToolRow { ChatToolRow(call: call, awaitsApproval: awaits, children: []) }
        #expect(row().plainName == "find page")
        #expect(row().input == "")
        #expect(row().state == .running)
        #expect(row(awaits: true).state == .waiting)
        call.output = "live"
        #expect(row().result == "live")
        call.arguments = ["path": .string("a/b")]
        #expect(row().input == "{\n  \"path\" : \"a/b\"\n}")
        (call.status, call.result) = (.done, .string("found"))
        #expect(row().result == "found")
        #expect(row().state == .done)
        call.background = true
        #expect(row().state == .inBackground)
        call.backgroundEnd = ChatBackgroundEnd(end: "cancelled")
        #expect(row().state == .stopped)
        call.declined = true
        #expect(row().state == .declined)
    }

    @Test(arguments: [
        ("tavily__tavily_search", "tavily search"), ("github__open_issue", "github open issue"),
        ("submit_job_run_post", "submit job run"), ("Read", "Read"), ("x_brand_new", "x brand new"), ("_", "_"),
        ("mcp__a", "mcp a"),
    ])
    func anUnknownToolHasAReadableName(_ tool: String, _ name: String) {
        let call = ChatToolCall(id: "a", tool: tool, status: .done)
        #expect(ChatToolRow(call: call, awaitsApproval: false, children: []).plainName == name)
    }

    @Test func aCallThatNamesItselfAsItsParentStillShows() {
        var message = ChatMessage(role: .assistant, text: "")
        var call = ChatToolCall(id: "a", tool: "t", status: .done)
        call.parentID = "a"
        message.tools = [call]
        #expect(work(ChatRowBuilder().rows([message], keys: ["m"], isNewest: true)).first?.items.count == 1)
    }

    @Test func newMessagesShowOnlyAwayFromTheEnd() {
        func answer(_ text: String) -> [ChatRow] { [ChatRow(id: "a", content: .answer(text))] }
        var end = ChatEndFollow()
        end.note(answer("a"), answer("ab"))
        #expect(!end.hasNewMessages)
        end.move(isAtEnd: false)
        end.note(answer("ab"), answer("ab") + [ChatRow(id: "w", content: .working(since: .now))])
        #expect(!end.hasNewMessages)
        end.note(answer("ab"), answer("abc"))
        #expect(end.hasNewMessages)
        end.move(isAtEnd: true)
        #expect(!end.hasNewMessages)
    }
}
