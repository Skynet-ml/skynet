import Testing

@testable import SkynetCore

struct ComputerChatRulesTests {
    static let approval = ComputerChatApproval(
        id: "a", turnID: "t", kind: .command, tool: "bash", command: "ls", folder: "web")
    static let working: [ComputerChatAction] = [
        .send(ComputerChatText("a")), .steer(ComputerChatText("a"), turnID: "t"),
        .queue(ComputerChatText("a")), .resumeQueue, .compact,
        .approve(approval), .answer(ComputerChatQuestion(id: "q", turnID: "t", items: []), [:]),
        .skip(ComputerChatQuestion(id: "q", turnID: "t", items: [])),
    ]
    static let safe: [ComputerChatAction] = [.takeBack(messageID: "m"), .stop(turnID: "t"), .deny(approval)]

    private func access(
        _ mode: ComputerChatMode?, limit: ComputerChatMode? = .supervised, connected: Bool = true, consent: Bool = true
    ) -> ComputerChatAccess {
        ComputerChatAccess(isConnected: connected, mode: mode, limit: limit, hasConsent: consent)
    }

    @Test(arguments: working)
    func workNeedsTheLimitAndConsent(_ action: ComputerChatAction) {
        let work = action.startsWork
        #expect(access(.supervised).obstacle(startsWork: work) == nil)
        #expect(access(.auto).obstacle(startsWork: work) == .modeAboveLimit)
        #expect(access(.auto, limit: .auto).obstacle(startsWork: work) == nil)
        #expect(access(.supervised, consent: false).obstacle(startsWork: work) == .noConsent)
        #expect(access(nil).obstacle(startsWork: work) == .loading)
        #expect(access(.supervised, limit: nil).obstacle(startsWork: work) == .loading)
        #expect(access(.supervised, connected: false).obstacle(startsWork: work) == .notConnected)
    }

    @Test(arguments: safe)
    func lessWorkNeedsOnlyTheConnection(_ action: ComputerChatAction) {
        #expect(access(.fullAccess, consent: false).obstacle(startsWork: action.startsWork) == nil)
        #expect(access(.supervised, connected: false).obstacle(startsWork: action.startsWork) == .notConnected)
    }

    @Test func eachApproveAndEachTextInAWiderModeAsksAgain() {
        for mode in ComputerChatMode.allCases {
            #expect(ComputerChatAction.approve(Self.approval).confirmation(in: mode) == .askAgain)
            #expect(ComputerChatAction.deny(Self.approval).confirmation(in: mode) == .none)
            #expect(ComputerChatAction.stop(turnID: "t").confirmation(in: mode) == .none)
            let text: ComputerChatConfirmation = mode == .supervised ? .openKey : .askAgain
            #expect(ComputerChatAction.send(ComputerChatText("a")).confirmation(in: mode) == text)
            #expect(ComputerChatAction.steer(ComputerChatText("a"), turnID: "t").confirmation(in: mode) == text)
            #expect(ComputerChatAction.queue(ComputerChatText("a")).confirmation(in: mode) == text)
        }
    }

    /// A queued message keeps its own mode, which can be wider than the mode of the chat.
    @Test func theQueueNeverGoesOnWithoutFaceID() {
        for mode in ComputerChatMode.allCases {
            #expect(ComputerChatAction.resumeQueue.confirmation(in: mode) == .askAgain)
        }
    }

    @Test func oldModeNamesAreRead() {
        #expect(ComputerChatMode(name: "ask") == .supervised)
        #expect(ComputerChatMode(name: "auto_safe") == .auto)
        #expect(ComputerChatMode(name: "yolo") == .fullAccess)
        #expect(ComputerChatMode(name: "auto_accept_edits") == .autoAcceptEdits)
        #expect(ComputerChatMode(name: "other") == nil)
        #expect(ComputerChatMode.allCases.sorted() == [.supervised, .autoAcceptEdits, .auto, .fullAccess])
    }
}
