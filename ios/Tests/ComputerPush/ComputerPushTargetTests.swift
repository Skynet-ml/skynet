import Foundation
import SkynetCore
import Testing

@testable import Skynet

struct ComputerPushTargetTests {
    @Test(arguments: [
        ("needs_you", ComputerPushTarget.Signal.needsYou), ("done", .done), ("failed", .failed),
        ("approve", nil), (nil, nil),
    ] as [(String?, ComputerPushTarget.Signal?)])
    func readsTheComputerTheChatAndTheSignal(_ name: String?, _ signal: ComputerPushTarget.Signal?) throws {
        var push: [AnyHashable: Any] = ["aps": ["alert": "Studio"], "path": "/computers/c-1/chats/Chat_9"]
        push["signal"] = name
        let target = try #require(ComputerPushTarget(userInfo: push))
        #expect(target.computerID == "c-1")
        #expect(target.chatID == "Chat_9")
        #expect(target.signal == signal)
    }

    @Test(arguments: [
        "", "/", "/chat?chat=a", "/optimizations/a", "/computers/a", "/computers/a/chats", "/computers/a/chats/",
        "/computers//chats/b", "/computers/a/chats/b/", "/computers/a/chats/b/approve", "/computers/a/files/b",
        "computers/a/chats/b", "//computers/a/chats/b", "https://evil.example/computers/a/chats/b",
        "/computers/../chats/b", "/computers/a/chats/b?approve=1", "/computers/a/chats/%2e",
        "/computers/a/chats/b\u{0301}",
        "/computers/a/chats/" + String(repeating: "b", count: 65),
    ])
    func refusesEachOtherPath(_ path: String) {
        #expect(ComputerPushTarget(userInfo: ["path": path]) == nil)
    }

    @Test func refusesAPushWithNoPath() {
        #expect(ComputerPushTarget(userInfo: [:]) == nil)
        #expect(ComputerPushTarget(userInfo: ["path": 1]) == nil)
    }

    @Test func saysThatARequestHasAnAnswer() throws {
        let answered = ComputerChatStatus(mode: .supervised, turnID: "t")
        var waiting = answered
        waiting.questions = [ComputerChatQuestion(id: "q", turnID: "t", items: [])]
        let needsYou = try target("needs_you")
        #expect(needsYou.notice(for: answered) == .requestClosed)
        #expect(needsYou.notice(for: waiting) == nil)
        #expect(try target("done").notice(for: answered) == nil)
    }

    @Test func aSilentPushNamesTheOneToRemove() {
        #expect(ComputerPushTarget.answeredEvent(userInfo: ["answered": "e1"]) == "e1")
        #expect(ComputerPushTarget.answeredEvent(userInfo: ["path": "/computers/a/chats/b"]) == nil)
    }

    private func target(_ signal: String) throws -> ComputerPushTarget {
        try #require(ComputerPushTarget(userInfo: ["path": "/computers/a/chats/b", "signal": signal]))
    }
}
