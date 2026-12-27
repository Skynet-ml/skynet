import Foundation
import Testing

@testable import SkynetCore

/// The chat of a run setup sends the setup with each message that starts a turn.
@MainActor
struct ChatComposerSetupTests {
    @MainActor final class Setup {
        var name = "First"
        var failure: ChatFailure?
        private(set) var chats: [String?] = []

        func read(_ chat: ChatModel.State) async throws -> [String: ChatJSON]? {
            chats.append(chat.conversationID)
            await Task.yield()
            if let failure { throw failure }
            return ["job_name": .string(name)]
        }
    }

    let server = FakeTurnServer()
    let clock = FakeChatClock()
    let setup = Setup()

    private func composer(isNew: Bool = false, repeatsSends: Bool = false) async -> ChatComposer {
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        if !isNew { server.rows = FakeChatBackend.turns(1) }
        let composer = ChatComposer(
            chat: chat, client: server.client(repeatsSends: repeatsSends), locale: { "en" }, timeZone: { "UTC" })
        composer.setup = setup.read
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    private func write(_ text: String, _ composer: ChatComposer) async {
        composer.setText(text)
        await composer.tap()
    }

    private func ended(_ composer: ChatComposer) async {
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
    }

    private var names: [String?] { server.sends.map { $0["wizard_state"]?.object?["job_name"]?.string } }

    @Test func theFirstAndTheNextMessageHaveTheSetupOfTheirOwnTime() async {
        let composer = await composer(isNew: true)
        await write("Hello", composer)
        // A message into the running turn starts no turn, so it has no setup.
        await write("Wait", composer)
        #expect(server.bodies(FakeTurnServer.steerPath).allSatisfy { $0["wizard_state"] == nil })
        server.finish()
        await ended(composer)
        setup.name = "Second"
        composer.setText("Go on")
        await composer.tap()
        #expect(names == ["First", "Second"])
        #expect(setup.chats == [nil, "c-1"])
        composer.stop()
    }

    @Test func anAnswerToAQuestionHasTheSetup() async throws {
        let composer = await composer()
        await write("Ask me", composer)
        server.emit("tool_start", #"{"id":"ask-1","tool":"ask_user","arguments":{}}"#)
        let result = #"{"questions":[{"question":"Which one?","options":[{"label":"A"},{"label":"B"}]}]}"#
        server.emit("tool_end", #"{"id":"ask-1","tool":"ask_user","status":"ok","result":\#(result)}"#)
        server.finish(
            "Which one?",
            tools: [
                .object([
                    "id": .string("ask-1"), "tool": .string("ask_user"), "status": .string("done"),
                    "payload": .object([
                        "result": try JSONDecoder().decode(ChatJSON.self, from: Data(result.utf8))
                    ]),
                ])
            ])
        await chatEventually("asks") { composer.state.question != nil }
        setup.name = "Second"
        composer.pick("A", question: 0)
        await composer.tap()
        #expect(names == ["First", "Second"])
        composer.stop()
    }

    /// The failed turn can have changed the setup, so the turn in its place reads it again.
    @Test func aFailedTurnGoesAgainWithTheNewestSetup() async {
        let composer = await composer()
        await write("Fix it", composer)
        server.finish()
        await ended(composer)
        setup.name = "Second"
        await composer.sendLastAgain()
        #expect(names == ["First", "Second"])
        #expect(server.sends[1]["regenerate"] == .bool(true))
        composer.stop()
    }

    /// The first send never arrived, so no turn saw its setup. The setup can be newer now.
    @Test(arguments: [false, true]) func aTapAfterALostMessageSendsTheNewestSetup(isNew: Bool) async {
        server.isIdempotent = false
        let composer = await composer(isNew: isNew)
        server.fault = .neverArrives
        await write("Hello", composer)
        #expect(composer.state.notice == .notConfirmed)
        setup.name = "Second"
        await composer.tap()
        if isNew { await composer.sendAgain() }
        #expect(names == ["First", "Second"])
        #expect(server.charges == 1)
        composer.stop()
    }

    /// The server took the message. The phone sends nothing, so it does not read the setup either.
    @Test func aMessageThatArrivedIsNotSentWithAnotherSetup() async {
        server.isIdempotent = false
        let composer = await composer()
        server.fault = .losesReply
        await write("Hello", composer)
        setup.name = "Second"
        await composer.tap()
        #expect(names == ["First"])
        #expect(setup.chats.count == 1)
        composer.stop()
    }

    /// With one id for one message, the server gives the first turn. A repeat by the client itself is the same.
    @Test func anAutomaticRepeatIsTheSameRequest() async {
        let composer = await composer(repeatsSends: true)
        server.fault = .losesReply
        await write("Hello", composer)
        #expect(server.sends.count == 2)
        #expect(server.sends[0] == server.sends[1])
        #expect(server.charges == 1)
        composer.stop()
    }

    @Test func aMessageDoesNotGoWithoutItsSetup() async {
        let composer = await composer()
        setup.failure = .unreachable
        await write("Hello", composer)
        #expect(server.sends.isEmpty)
        #expect(composer.state.notice == .notSent(.unreachable))
        #expect(composer.state.text == "Hello")
        #expect(composer.action == .send)
        setup.failure = nil
        await composer.tap()
        #expect(names == ["First"])
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test func aChatThatIsNoSetupSendsNoSetup() async {
        let composer = await composer()
        composer.setup = nil
        await write("Hello", composer)
        #expect(server.sends[0]["wizard_state"] == nil)
        composer.stop()
    }
}
