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

    private func composer(isNew: Bool = false, keys: @escaping @MainActor () -> [ProviderKey]? = { nil }) async -> ChatComposer {
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        if !isNew { server.rows = FakeChatBackend.turns(1) }
        let composer = ChatComposer(
            chat: chat, client: server.client(), locale: { "en" }, timeZone: { "UTC" },
            keys: keys)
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

    /// A tap sends the message again with its id. When no turn ran, the newest setup counts.
    @Test(arguments: [false, true]) func aTapAfterALostMessageSendsTheNewestSetup(isNew: Bool) async {
        let composer = await composer(isNew: isNew)
        (server.fault, server.faultStays) = (.neverArrives, true)
        await write("Hello", composer)
        #expect(composer.state.notice == .notConfirmed)
        (server.fault, server.faultStays) = (nil, false)
        setup.name = "Second"
        await composer.tap()
        #expect(names.first == "First" && names.last == "Second")
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(composer.chat.state.conversationID == "c-1")
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// The server gives the first turn and does not read the setup of the repeat. A new chat gets its id here.
    @Test(arguments: [(false, false), (false, true), (true, false), (true, true)])
    func aRepeatOfAMessageThatArrivedGivesItsTurn(isNew: Bool, hasNoLog: Bool) async {
        let composer = await composer(isNew: isNew)
        (server.fault, server.faultStays) = (.losesReply, true)
        await write("Hello", composer)
        (server.fault, server.faultStays) = (nil, false)
        server.hasNoLog = hasNoLog
        setup.name = "Second"
        await composer.tap()
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(composer.chat.state.conversationID == "c-1")
        #expect(composer.state.text == "")
        #expect(composer.state.notice == nil)
        #expect(composer.chat.state.isWorking)
        composer.stop()
    }

    /// Nobody knows whether the first send arrived, so "not sent" would be wrong.
    @Test func aRepeatWithNoSetupStaysNotConfirmed() async {
        let composer = await composer()
        (server.fault, server.faultStays) = (.losesReply, true)
        await write("Hello", composer)
        (server.fault, server.faultStays) = (nil, false)
        let count = server.sends.count
        setup.failure = .unreachable
        await composer.tap()
        #expect(server.sends.count == count)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.state.text == "Hello")
        setup.failure = nil
        await composer.tap()
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        composer.stop()
    }

    /// The client repeats by itself with the same request.
    @Test func anAutomaticRepeatIsTheSameRequest() async {
        let composer = await composer()
        server.fault = .losesReply
        await write("Hello", composer)
        #expect(server.sends.count == 2)
        #expect(server.sends[0] == server.sends[1])
        #expect(server.charges == 1)
        composer.stop()
    }

    /// The key of the person can stop to work while the phone reads the setup.
    @Test func aKeyThatFailsDuringTheReadStopsOnlyANewMessage() async throws {
        final class Saved { var keys: [ProviderKey] = [] }
        let key = try JSONDecoder().decode(
            ProviderKey.self, from: Data(ProviderKeysServer.Saved(id: "a").json.utf8))
        let saved = Saved()
        saved.keys = [key]
        let composer = await composer(keys: { saved.keys })
        composer.setModel(
            ChatModelChoice(
                .object([
                    "value": .string("openai/gpt-x"), "label": .string("Name"), "available": .bool(true),
                    "byok_provider": .string("openai"),
                ]), onKey: true))
        (server.fault, server.faultStays) = (.losesReply, true)
        await write("Hello", composer)
        (server.fault, server.faultStays) = (nil, false)
        composer.setup = { _ in
            saved.keys = []
            return [:]
        }
        await composer.tap()
        #expect(server.ids("Hello").count == 1 && server.charges == 1)
        #expect(composer.state.text == "")
        server.finish()
        await ended(composer)

        saved.keys = [key]
        await write("Next", composer)
        #expect(server.ids("Next").isEmpty)
        #expect(composer.state.text == "Next")
        #expect(composer.action == .none(.keyDeleted("OpenAI")))
        composer.stop()
    }

    @Test func aMessageDoesNotGoWithoutItsSetup() async {
        let composer = await composer()
        // The consent has no part in this failure, so the person reads the question one time.
        var asked: [Bool] = []
        composer.requireConsent = {
            asked.append($0)
            return true
        }
        setup.failure = .unreachable
        await write("Hello", composer)
        #expect(server.sends.isEmpty)
        #expect(asked == [false])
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
