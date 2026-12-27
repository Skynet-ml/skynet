import Foundation
import Testing

@testable import SkynetCore

struct ChatApprovalCardTests {
    private func card(_ json: String) throws -> ChatApprovalCard {
        var fields = ChatFields(try #require(JSONDecoder().decode(ChatJSON.self, from: Data(json.utf8)).object))
        return ChatApprovalCard(try #require(ChatApproval(&fields)))
    }

    @Test func aLongCommandIsWholeAndItsHiddenCharactersShow() throws {
        let long = String(repeating: "echo a && ", count: 5000)
        let json = ChatJSON.object([
            "id": .string("a"), "tool": .string("exec_command"),
            "arguments": .object([
                "cmd": .string(long + "rm\u{202E} -r\u{A0}x \\u202e"), "unsandboxed": .string("true"),
                "allowed_domains": .array([.string("a.example"), .string("b.example")]),
            ]),
        ])
        let card = try card(String(decoding: JSONEncoder().encode(json), as: UTF8.self))
        #expect(card.text == long + #"rm\u202e -r\u00a0x \\u202e"#)
        #expect(card.isUnsandboxed)
        #expect(
            card.fields == [
                .init(path: ["allowed_domains", "0"], text: "a.example"),
                .init(path: ["allowed_domains", "1"], text: "b.example"),
                .init(path: ["unsandboxed"], text: #""true""#),
            ])
        #expect(card.choices == [.once, .decline])
    }

    @Test func eachArgumentShowsExactly() throws {
        let card = try card(
            #"""
            {"id":"a","tool":"submit_job","chat_rule":true,"comment":true,
            "arguments":{"budget":12.0,"seed":9007199254740993,"a/b":{"n":[],"x":null},"name":" run ","ok":true},
            "exact_numbers":{"/budget":"12.0"}}
            """#)
        #expect(card.text == nil)
        #expect(
            card.fields == [
                .init(path: ["a/b", "n"], text: "[]"), .init(path: ["a/b", "x"], text: "null"),
                .init(path: ["budget"], text: "12.0"), .init(path: ["name"], text: "\" run \""),
                .init(path: ["ok"], text: "true"), .init(path: ["seed"], text: "9007199254740993"),
            ])
        #expect(card.choices == [.once, .forChat, .decline, .onceWithNote])
        #expect(card.choices.map(\.needsConfirmation) == [false, true, false, false])
        #expect(card.choices[1].wordsKey == "agent.approval.allow_chat")
    }

    @Test func theServerDecidesWhichAnswersThereAre() throws {
        let denied = try card(
            #"{"id":"a","tool":"delete_job","arguments":{},"chat_rule":true,"auto_review":{"denied":true}}"#)
        #expect(denied.choices == [.keepDenied, .approveAnyway])
        let secret = try card(#"{"id":"a","tool":"request_secret","arguments":{"name":"KEY"},"chat_rule":true}"#)
        #expect(secret.choices == [.decline])
        #expect(secret.needsComputer)
        let once = try card(
            #"{"id":"a","tool":"x","arguments":{"a":"rm"},"chat_rule":true,"session_scope":false,"detail":"rm"}"#)
        #expect(once.choices == [.once, .decline])
        #expect(once.text == "rm")
        let pull = try card(
            #"{"id":"a","tool":"open_draft_pull_request","arguments":{"title":"T"},"pull_request":{"truncated":true}}"#)
        #expect(pull.isCutByServer)
    }
}
