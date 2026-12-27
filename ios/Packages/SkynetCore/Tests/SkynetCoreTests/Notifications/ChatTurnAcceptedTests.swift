import Foundation
import Testing

@testable import SkynetCore

/// The moment for the question about notifications: the server took a turn that the person sent.
@MainActor @Suite(.timeLimit(.minutes(1))) struct ChatTurnAcceptedTests {
    private final class Count {
        var value = 0
    }

    private let server = FakeTurnServer()
    private let clock = FakeChatClock()
    private let accepted = Count()

    private func composer(isNew: Bool = false) async -> ChatComposer {
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        if !isNew { server.rows = FakeChatBackend.turns(1) }
        let composer = ChatComposer(chat: chat, client: server.client(), locale: { "en" })
        composer.onTurnAccepted = { [accepted] in accepted.value += 1 }
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    private func write(_ text: String, _ composer: ChatComposer) async {
        composer.setText(text)
        await composer.tap()
    }

    @Test(arguments: [false, true]) func anAcceptedTurnTellsOneTime(isNew: Bool) async {
        let composer = await composer(isNew: isNew)
        #expect(accepted.value == 0)
        await write("Fix the test", composer)
        #expect(accepted.value == 1)
        #expect(composer.chat.state.conversationID == "c-1")
        server.finish("Done.")
        await chatEventually("ended") { !composer.chat.state.isWorking }
        #expect(accepted.value == 1)
        await write("More", composer)
        #expect(accepted.value == 2)
        composer.stop()
    }

    @Test func aRefusedOrUnsentTurnTellsNothing() async {
        let composer = await composer()
        server.fault = .status(402)
        await write("Fix the test", composer)
        #expect(composer.state.notice == .emptyBalance)
        server.isOnline = false
        await write("Fix the test", composer)
        #expect(accepted.value == 0)
        composer.stop()
    }

    @Test func aTurnThatIsRepeatedAfterALostReplyTellsOneTime() async {
        let composer = await composer()
        server.fault = .losesReply
        await write("Fix the test", composer)
        #expect(server.sends.count == 2)
        #expect(accepted.value == 1)
        composer.stop()
    }

    @Test(arguments: [false, true]) func aTurnThatThePersonRepeatsAfterLostRepliesTellsOneTime(isNew: Bool) async {
        let composer = await composer(isNew: isNew)
        server.fault = .losesReply
        server.faultStays = true
        await write("Fix the test", composer)
        #expect(composer.state.notice == .notConfirmed)
        #expect(accepted.value == 0)
        server.fault = nil
        await composer.tap()
        #expect(server.charges == 1)
        #expect(accepted.value == 1)
        composer.stop()
    }

    /// The chat loads again and shows the message, so nobody taps "Send" a second time.
    @Test func aLostTurnThatTheChatShowsTellsOneTime() async {
        let composer = await composer()
        server.fault = .losesReply
        server.faultStays = true
        await write("Fix the test", composer)
        #expect(accepted.value == 0)
        server.fault = nil
        await composer.chat.refresh()
        #expect(composer.state.text == "")
        #expect(accepted.value == 1)
        await composer.chat.refresh()
        #expect(accepted.value == 1)
        composer.stop()
    }

    /// "Send again" brought the same words, so the lost message goes without a word of its own.
    @Test func theSameWordsInTwoSendsTellOneTime() async {
        let composer = await composer()
        server.fault = .neverArrives
        server.faultStays = true
        await write("Question 0", composer)
        #expect(composer.state.notice == .notConfirmed)
        server.fault = nil
        await composer.sendLastAgain()
        #expect(server.charges == 1)
        await composer.chat.refresh()
        #expect(accepted.value == 1)
        composer.stop()
    }

    @Test func aSteerAnApprovalAndAStopTellNothing() async {
        let composer = await composer()
        await write("Fix the test", composer)
        #expect(accepted.value == 1)
        server.routes[FakeTurnServer.steerPath] = { _ in (200, .object(["id": .string("s-1")])) }
        await write("Also the docs", composer)
        #expect(composer.state.steers.count == 1)
        server.routes[FakeTurnServer.root + "/confirm"] = { _ in (200, .object(["resolved": .bool(true)])) }
        server.emit("tool_start", #"{"id":"a-1","tool":"exec_command","arguments":{}}"#)
        server.emit("pending_approval", #"{"id":"a-1","tool":"exec_command","arguments":{"cmd":"ls"}}"#)
        await chatEventually("asks") { composer.state.approvals.count == 1 }
        await composer.choose(.once, approval: "a-1")
        #expect(composer.state.approvals.first?.phase == .sent(.once))
        server.routes[FakeTurnServer.root + "/stop"] = { _ in (204, .null) }
        await composer.stopTurn()
        #expect(!composer.chat.state.isWorking)
        #expect(accepted.value == 1)
        composer.stop()
    }
}
