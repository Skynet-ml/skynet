import Foundation
import Testing

@testable import SkynetCore

private let run = "3f0c1a52-7f7e-4a07-9f0b-0d3a1f2b4c5d"

@Suite struct PushTargetTests {
    @Test func knownPaths() {
        #expect(PushTarget(path: "/optimizations/\(run)") == .run(run))
        #expect(PushTarget(path: "/chat?chat=\(run)") == .chat(run))
        #expect(PushTarget(userInfo: ["aps": ["badge": 1], "path": "/chat?chat=\(run)"]) == .chat(run))
    }

    @Test(arguments: [
        "", "/", "/chat", "/chat?chat=", "/chat?new=1", "/chat?chat=a&new=1", "/chat?chat=a#b", "/chat/share/abc",
        "/optimizations", "/optimizations/", "/optimizations/a/", "/optimizations/a/b", "/optimizations/a?tab=x",
        "/optimizations/..", "/optimizations/%2e%2e", "/optimizations/a%2Fb", "/optimizations/a%00",
        "/optimizations/a\\b", "/optimizations/a b", "/optimizations/a\n", "/optimizations/\u{0661}",
        "/optimizations/a\u{0301}", "/optimizations/\u{FF41}", "/OPTIMIZATIONS/a", "//optimizations/a",
        "//evil.example/optimizations/a", "/\\evil.example", "optimizations/a", " /optimizations/a",
        "https://evil.example/optimizations/a", "https://skynetml.com/optimizations/a",
        "skynet-ios://link/callback", "javascript:alert(1)", "/?settings=notifications", "/storage",
        "/optimizations/" + String(repeating: "a", count: 37),
    ])
    func otherPathsOpenTheInbox(path: String) {
        #expect(PushTarget(path: path) == .inbox)
    }

    @Test func missingOrWrongTypeOpensTheInbox() {
        #expect(PushTarget(path: nil) == .inbox)
        #expect(PushTarget(userInfo: [:]) == .inbox)
        #expect(PushTarget(userInfo: ["path": 7]) == .inbox)
        #expect(PushTarget(userInfo: ["path": ["/optimizations/a"]]) == .inbox)
    }

    @Test func noBannerForTheScreenInFront() {
        #expect(!PushTarget.chat("a").showsBanner(visible: .chat("a"), owner: "ann", account: ann))
        #expect(!PushTarget.run("a").showsBanner(visible: .run("a"), owner: "ann", account: ann))
        #expect(PushTarget.chat("a").showsBanner(visible: .chat("b"), owner: "ann", account: ann))
        #expect(PushTarget.chat("a").showsBanner(visible: .run("a"), owner: "ann", account: ann))
        #expect(PushTarget.chat("a").showsBanner(visible: nil, owner: "ann", account: ann))
        #expect(PushTarget.inbox.showsBanner(visible: .inbox, owner: "ann", account: ann))
    }

    @Test func noBannerForAnotherAccount() {
        #expect(!PushTarget.chat("a").showsBanner(visible: nil, owner: "ann", account: ben))
        #expect(!PushTarget.chat("a").showsBanner(visible: nil, owner: "ann", account: nil))
    }
}

@Suite struct PendingPushTests {
    @Test func waitsForTheSignInAndOpensOnce() {
        var pending = PendingPush()
        pending.tapped(.chat("a"), owner: "ann")
        #expect(pending.take(for: nil) == nil)
        let newSignIn = NotificationAccount(username: "ann", sessionID: "link-2")
        #expect(pending.take(for: newSignIn) == .chat("a"))
        #expect(pending.take(for: newSignIn) == nil)
    }

    @Test func isDroppedForAnotherAccount() {
        var pending = PendingPush()
        pending.tapped(.chat("a"), owner: "ann")
        #expect(pending.take(for: ben) == nil)
        #expect(pending.take(for: ann) == nil)
    }

    @Test func theLastTapWinsAndAnUnknownOwnerOpensTheInbox() {
        var pending = PendingPush()
        pending.tapped(.chat("a"), owner: "ann")
        pending.tapped(.run("b"), owner: "ann")
        #expect(pending.take(for: ann) == .run("b"))
        pending.tapped(.run("b"), owner: nil)
        #expect(pending.take(for: ann) == .inbox)
    }
}
