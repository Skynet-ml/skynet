import Foundation
import Testing

@testable import SkynetCore

@Suite struct ChatPageTests {
    /// The messages of a transcript, without what only one side can know.
    private func messages(_ json: ChatJSON, dropping names: Set<String> = []) -> [ChatJSON] {
        func clean(_ json: ChatJSON) -> ChatJSON {
            switch json {
            case let .array(items): .array(items.map(clean))
            case let .object(fields): .object(fields.filter { !names.contains($0.key) }.mapValues(clean))
            default: json
            }
        }
        return (json.object?["messages"]?.array ?? []).map { message in
            guard message.object?["role"] == .string("assistant") else { return clean(message) }
            // The live reply has no id.
            return clean(.object(message.object!.filter { $0.key != "id" }))
        }
    }

    /// What the server stores for a turn reads as the same transcript that the live turn gives.
    @Test(arguments: StoredChats.names)
    func aStoredTurnReadsAsTheLiveOne(_ name: String) throws {
        var page = try #require(ChatPage(StoredChats.json(name)))
        // The server stores no answer to an approval. It stores summaries that came after the end, or it uses
        // the thought itself. And the route stores a compaction, not the code that made this data.
        let dropped: Set = ["declined", "auto_review_denied", "summary", "compaction", "side_cents"]
        let last = page.messages.count - 1
        if name == "todos" {
            // The server ends the last step of a turn that went well.
            #expect(page.messages[last].todos?.steps.last?.status == .completed)
            page.messages[last].todos?.steps[1].status = .inProgress
        } else if name == "error" {
            // This text came after the error, so the live chat ignores it.
            page.messages[last].text = page.messages[last].text.replacingOccurrences(of: "late text", with: "")
        }
        let stored = ChatTranscript(conversationID: page.id, title: page.title, messages: page.messages)
        let live = messages(ChatFixture.named(name).transcript, dropping: dropped)
        #expect(messages(stored.neutral, dropping: dropped) == live)
    }

    @Test func aStoredThoughtHasItsSummary() throws {
        let page = try #require(ChatPage(StoredChats.json("thinking")))
        #expect(page.messages[1].thinking.map(\.summary) == ["Read the test", "Found the wrong value"])
    }

    @Test func aStoredCompactionAndOldFormsAreRead() throws {
        let page = try #require(
            ChatPage(
                .object([
                    "id": .string("c"),
                    "messages": .array([
                        FakeChatBackend.message(
                            1, "user", "",
                            [
                                "compaction": .object([
                                    "summary": .string("Before"), "reason": .string("manual"),
                                    "summarized_turns": .integer(4), "cents": .number(0.5),
                                ]),
                                "side_cents": .number(1.5),
                                "media": .array([
                                    .object(["id": .string("f"), "name": .string("a.png"), "kind": .string("image")])
                                ]),
                            ]),
                        FakeChatBackend.message(2, "assistant", "Hi", ["commentary": .string("I look.")]),
                    ]),
                ])))
        #expect(page.messages[0].compaction?.summary == "Before")
        #expect(page.messages[0].compaction?.summarizedTurns == 4)
        #expect(page.messages[0].sideCents == 1.5)
        #expect(page.messages[0].media.map(\.name) == ["a.png"])
        #expect(page.messages[0].createdAt == Date(timeIntervalSince1970: 1_798_365_600))
        #expect(page.messages[1].narration.map(\.text) == ["I look."])
        #expect(!page.hasMore)
        #expect(page.turnID == nil)
    }

    /// A newer server can store parts and forms that this version does not know.
    @Test func unknownPartsBreakNothing() throws {
        let notice = { (kind: String) in
            ChatJSON.object(["level": .string("info"), "kind": .string(kind), "message": .string("")])
        }
        let page = try #require(
            ChatPage(
                .object([
                    "id": .string("c"), "x_new": .integer(1),
                    "messages": .array([
                        .string("?"),
                        FakeChatBackend.message(
                            1, "assistant", "Hi",
                            [
                                "x_part": .array([]), "thinking": .string("?"), "todos": .array([]),
                                "notices": .array([
                                    .integer(1), notice("x_new"), notice("session_restarted"),
                                ]),
                                "tool_calls": .array([
                                    .integer(1),
                                    .object([
                                        "id": .string("a"), "tool": .string("x_tool"), "status": .string("x"),
                                        "payload": .object(["x": .bool(true)]),
                                    ]),
                                ]),
                            ]),
                    ]),
                ])))
        #expect(page.messages.map(\.text) == ["Hi"])
        #expect(page.messages[0].tools.map(\.tool) == ["x_tool"])
        #expect(page.messages[0].notices.map(\.kind) == ["session_restarted"])
        #expect(page.messages[0].tools[0].status == .done)
        #expect(page.messages[0].todos == nil)
        #expect(ChatPage(.array([])) == nil)
    }

    /// The server counts only the agent's own calls before a thought.
    @Test func aThoughtAfterASubagentKeepsItsPlace() throws {
        func call(_ id: String, parent: String? = nil) -> ChatJSON {
            .object([
                "id": .string(id), "tool": .string("t"), "status": .string("done"),
                "payload": .object(["parentId": .text(parent)]),
            ])
        }
        var fields = ChatFields([
            "role": .string("assistant"), "tool_calls": .array([call("s"), call("s1", parent: "s"), call("b")]),
            "thinking": .array([
                .object(["reasoning": .string("last"), "toolsBefore": .integer(2)])
            ]),
        ])
        #expect(ChatMessage(stored: &fields).thinking.map(\.afterTools) == [3])
    }

    /// The start of the sandbox lies on the user's message. A turn that failed in it has no reply.
    @Test func aFailedStartShowsWithNoReply() throws {
        let steps = ChatJSON.array([.object(["id": .string("sandbox"), "state": .string("failed")])])
        let rows = [
            FakeChatBackend.message(1, "user", "One", ["start_steps": steps]),
            FakeChatBackend.message(2, "user", "Two", ["start_steps": steps]),
            FakeChatBackend.message(3, "assistant", "Hi"),
        ]
        let page = try #require(ChatPage(.object(["id": .string("c"), "messages": .array(rows)])))
        #expect(page.messages.map(\.id) == [1, nil, 2, 3])
        #expect(page.messages.map { $0.startSteps.count } == [0, 1, 0, 1])
    }

    @Test(arguments: [
        ("2026-12-27T10:00:00.250000Z", 0.25), ("2026-12-27T10:00:00", 0), ("2026-12-27T12:00:00+02:00", 0),
    ])
    func aServerTimeIsRead(_ text: String, fraction: Double) throws {
        let date = try #require(ChatJSON.string(text).date)
        #expect(abs(date.timeIntervalSince1970 - 1_798_365_600 - fraction) < 0.001)
        #expect(ChatJSON.string("yesterday").date == nil)
    }
}
