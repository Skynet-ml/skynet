import Foundation
import Testing

@testable import SkynetCore

/// Something newer happens while the composer waits for an answer. A late answer must not change it.
///
/// No test awaits a call that can wait at a gate, so a broken rule fails a test and does not stop the suite.
@MainActor
struct ChatComposerRaceTests {
    let server = FakeTurnServer()
    let clock = FakeChatClock()

    private static let withdraw = FakeTurnServer.steerPath + "/withdraw"
    private static let confirm = FakeTurnServer.root + "/confirm"
    private static let chatPath = "/agent/conversations/c-1"
    private static let listPath = "/agent/conversations"

    private func composer(isNew: Bool = false, repeatsSends: Bool = true) async -> ChatComposer {
        if !isNew, server.rows.isEmpty { server.rows = FakeChatBackend.turns(1) }
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        let composer = ChatComposer(
            chat: chat, client: server.client(repeatsSends: repeatsSends), locale: { "en" }, timeZone: { "UTC" })
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    private func write(_ text: String, _ composer: ChatComposer) async {
        composer.setText(text)
        await composer.tap()
    }

    /// A turn of this phone with one message that the agent did not read.
    private func steered(_ text: String = "Also the docs") async -> ChatComposer {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[FakeTurnServer.steerPath] = { _ in (200, .object(["id": .string("s-1")])) }
        await write(text, composer)
        #expect(composer.state.steers.map(\.id) == ["s-1"])
        return composer
    }

    private func answer(_ ids: [String], _ delivered: [String] = []) -> (Int, ChatJSON) {
        (
            200,
            .object([
                "ids": .array(ids.map(ChatJSON.string)), "delivered": .array(delivered.map(ChatJSON.string)),
            ])
        )
    }

    private func hold(_ path: String, _ gate: ChatGate, then route: @escaping FakeTurnServer.Route) {
        server.routes[path] = { body in
            await gate.pass()
            return try await route(body)
        }
    }

    // MARK: Send

    @Test func textOfTheLookBeforeANewChatStays() async {
        let composer = await composer(isNew: true, repeatsSends: false)
        let gate = ChatGate()
        hold(Self.listPath, gate) { _ in (200, .array([])) }
        composer.setText("hello")
        let send = Task { await composer.tap() }
        await chatEventually("looks") { gate.isReached }
        composer.setText("hello world")
        gate.open()
        await send.value
        #expect(server.sends[0].text("user_message") == "hello")
        #expect(composer.state.text == "hello world")
        composer.stop()
    }

    /// The person picks other options after the tap. They are for the next message.
    @Test func aSendKeepsTheOptionsAndThePlaceOfItsTap() async {
        let composer = await composer(isNew: true, repeatsSends: false)
        composer.setRepository("acme/app")
        let gate = ChatGate()
        hold(Self.listPath, gate) { _ in (200, .array([])) }
        composer.setText("hello")
        let send = Task { await composer.tap() }
        await chatEventually("looks") { gate.isReached }
        composer.setTrustMode(.fullAccess)
        composer.setRepository("acme/other")
        composer.setEnvironment("env-1")
        gate.open()
        await send.value
        #expect(server.sends[0].text("trust_mode") == "supervised")
        #expect(server.sends[0]["workspace"]?.object?["repository"] == .string("acme/app"))
        #expect(server.sends[0]["environment_id"] == nil)
        // The page shows where the chat really is.
        #expect(composer.state.place == ChatPlace(repository: "acme/app"))
        #expect(composer.state.trustMode == .fullAccess)
        composer.stop()
    }

    @Test func anAnswerThatIsOnItsWayDoesNotChange() async {
        server.rows = [
            FakeChatBackend.message(1, "user", "Plan"),
            FakeChatBackend.message(
                2, "assistant", "Choose.",
                [
                    "tool_calls": .array([
                        .object([
                            "id": .string("q-1"), "tool": .string("ask_user"), "status": .string("done"),
                            "payload": .object([
                                "result": .object([
                                    "question": .string("Which?"),
                                    "options": .array([
                                        .object(["label": .string("A")]), .object(["label": .string("B")]),
                                    ]),
                                ])
                            ]),
                        ])
                    ])
                ]),
        ]
        let composer = await composer()
        composer.pick("A", question: 0)
        let gate = ChatGate()
        server.beforeStream = { await gate.pass() }
        server.fault = .losesReply
        let send = Task { await composer.tap() }
        await chatEventually("on its way") { gate.isReached }
        // The page would lose these words with the accepted message.
        composer.pick("B", question: 0)
        composer.answer("C", question: 0)
        #expect(composer.state.question?.values(0) == ["A"])
        gate.open()
        await send.value
        composer.stop()
    }

    /// The app goes to the background while an old server's chat is read before a second send.
    @Test func aReadThatIsCutShortIsNoProofThatAMessageIsMissing() async {
        server.isIdempotent = false
        let composer = await composer(repeatsSends: false)
        server.fault = .losesReply
        await write("Fix the test", composer)
        let gate = ChatGate()
        let rows = server.rows
        hold(Self.chatPath, gate) { _ in
            (200, .object(["id": .string("c-1"), "messages": .array(rows), "has_more": .bool(false)]))
        }
        let send = Task { await composer.tap() }
        await chatEventually("reads") { gate.isReached }
        composer.stop()
        gate.open()
        await send.value
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.state.text == "Fix the test")
    }

    /// Another device wrote in the chat, and the read before the second send shows it.
    @Test func aSecondSendDoesNotGoIntoAChatThatChanged() async {
        server.isIdempotent = false
        let composer = await composer(repeatsSends: false)
        server.fault = .neverArrives
        await write("Fix the test", composer)
        server.startElsewhere("From the web")
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        #expect(composer.state.notice == .newerMessages)
        #expect(composer.state.text == "Fix the test")
        #expect(composer.action == .none(.turnOfAnotherDevice))
        composer.stop()
    }

    /// The lost message arrived, and then another device started a newer turn. The key here is not for that turn.
    @Test func theKeyOfAnOldMessageIsNotForANewerTurn() async {
        server.isIdempotent = false
        let composer = await composer(repeatsSends: false)
        server.fault = .losesReply
        await write("Fix the test", composer)
        server.finish("I fixed it.")
        server.startElsewhere("From the web")
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(composer.state.text == "")
        #expect(composer.chat.state.isWorking)
        #expect(!composer.canStop)
        composer.stop()
    }

    /// The turn ends before the composer hears that it began, and the chat shows a newer turn already.
    @Test func aSendKnowsItsOwnTurn() async throws {
        let model = ChatModel(source: server.source("c-1"), pace: clock.pace)
        server.rows = FakeChatBackend.turns(1)
        model.start()
        await chatEventually("loaded") { model.state.phase == .ready }
        let request = ChatTurnRequest(message: "Fix the test", conversationID: "c-1")
        let message = ChatMessage(role: .user, text: "Fix the test")
        let turn = try await model.send(message, server.client(repeatsSends: true).send(request))
        #expect(turn == "t-1")
        model.stop()
    }

    /// The person closes the page while the app looks for a lost new chat.
    @Test func aChatThatIsFoundInTheBackgroundIsNotFollowed() async {
        server.isIdempotent = false
        let composer = await composer(isNew: true, repeatsSends: false)
        server.fault = .losesReply
        await write("Hello", composer)
        let gate = ChatGate()
        let list = ChatJSON.array([
            .object(["id": .string("c-1"), "created_at": .string("2026-12-27T10:05:00Z")])
        ])
        hold(Self.listPath, gate) { _ in (200, list) }
        let look = Task { await composer.tap() }
        await chatEventually("looks") { gate.isReached }
        composer.stop()
        gate.open()
        await look.value
        await chatSettle()
        #expect(composer.chat.state.conversationID == "c-1")
        #expect(!server.requests.contains { $0.path.contains("/turns/") })
        composer.start()
        await chatEventually("live") { composer.chat.state.connection == .live && composer.canStop }
        composer.stop()
    }

    // MARK: Steer

    @Test func aSteerWithNoAnswerIsNotSentAgainByATap() async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[FakeTurnServer.steerPath] = { _ in throw FakeTurnServer.Lost() }
        await write("Also the docs", composer)
        #expect(composer.state.notice == .notConfirmed)
        for draft in ["Also the docs", " Also the docs, please "] {
            composer.setText(draft)
            #expect(composer.action == .none(.notConfirmed))
            #expect(composer.canStop)
            await composer.tap()
        }
        #expect(server.bodies(FakeTurnServer.steerPath).count == 1)
        // Other words are another message.
        composer.setText("Be quick")
        #expect(composer.action == .steer)

        composer.setText("Also the docs")
        server.routes[FakeTurnServer.steerPath] = { _ in (200, .object(["id": .string("s-2")])) }
        #expect(composer.canSendAgain)
        await composer.sendAgain()
        #expect(server.bodies(FakeTurnServer.steerPath).count == 2)
        #expect(composer.state.steers.map(\.id) == ["s-2"])
        #expect(composer.state.text == "")
        composer.setText("Also the docs")
        #expect(composer.action == .steer)
        composer.stop()
    }

    /// The person writes on while a steer gets lost.
    @Test func aLostSteerIsKnownAlsoWhenTheDraftChanged() async {
        let composer = await composer()
        await write("Fix the test", composer)
        let gate = ChatGate()
        hold(FakeTurnServer.steerPath, gate) { _ in throw FakeTurnServer.Lost() }
        composer.setText("Also the docs")
        let steer = Task { await composer.tap() }
        await chatEventually("on its way") { gate.isReached }
        composer.setText("Also the docs and more")
        gate.open()
        await steer.value
        #expect(composer.state.text == "Also the docs and more")
        #expect(composer.action == .none(.notConfirmed))
        composer.stop()
    }

    /// The agent read another message that has the same words in it. The lost one stays in the draft.
    @Test(arguments: ["Fix the docs and the tests", "the docs"])
    func anotherMessageWithTheSameWordsIsNoProof(known: String) async {
        let composer = await steered(known)
        server.routes[FakeTurnServer.steerPath] = { _ in throw FakeTurnServer.Lost() }
        await write("the docs", composer)
        server.emit("steer_applied", #"{"ids":["s-1"],"text":"\#(known)"}"#)
        await chatEventually("read") { composer.state.steers.isEmpty }
        #expect(composer.state.text == "the docs")
        #expect(composer.action == .none(.notConfirmed))
        // Two messages in one event: the known one, and the lost one.
        server.emit("steer_applied", #"{"ids":["s-1","s-9"],"text":"\#(known)\n\nthe docs"}"#)
        await chatEventually("read too") { composer.state.text.isEmpty }
        composer.stop()
    }

    /// The turn ended with no sign of the lost steer, so the agent did not read it.
    @Test func theEndOfTheTurnFreesALostSteer() async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[FakeTurnServer.steerPath] = { _ in throw FakeTurnServer.Lost() }
        await write("Also the docs", composer)
        server.finish()
        await chatEventually("ended") { composer.action == .send }
        #expect(composer.state.text == "Also the docs")
        #expect(composer.state.notice == .messagesReturned(isSure: false))
        #expect(server.sends.count == 1)
        composer.stop()
    }

    /// The phone missed the event, but the stored chat has the message.
    @Test func theStoredChatShowsThatALostSteerWasRead() async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[FakeTurnServer.steerPath] = { _ in throw FakeTurnServer.Lost() }
        await write("Also the docs", composer)
        composer.stop()
        server.rows.append(FakeChatBackend.message(4, "user", "Also the docs", ["steer": .bool(true)]))
        server.finish("Done.", isStop: true)
        composer.start()
        await chatEventually("ended") { composer.chat.state.turnID == nil }
        await chatEventually("read") { composer.state.text.isEmpty }
        composer.stop()
    }

    // MARK: End of a turn

    @Test func aLateSettleLeavesTheNewTurnAlone() async {
        let composer = await steered()
        let gate = ChatGate()
        hold(Self.withdraw, gate) { _ in answer(["s-1"]) }
        server.finish()
        await chatEventually("settles") { gate.isReached }
        await write("Next", composer)
        #expect(composer.canStop)
        server.routes[FakeTurnServer.steerPath] = { _ in (200, .object(["id": .string("s-2")])) }
        await write("And more", composer)
        composer.setText("Draft")
        gate.open()
        await chatEventually("back") { composer.state.text == "Also the docs\n\nDraft" }
        #expect(composer.canStop)
        #expect(composer.action == .steer)
        #expect(composer.state.steers.map(\.id) == ["s-2"])
        composer.stop()
    }

    /// The text comes back while the next message is on its way. Only the sent words leave the draft.
    @Test func textThatReturnsDuringASendDoesNotKeepTheSentWords() async {
        let composer = await steered()
        let settle = ChatGate(), stream = ChatGate()
        hold(Self.withdraw, settle) { _ in answer(["s-1"]) }
        server.finish()
        await chatEventually("settles") { settle.isReached }
        server.beforeStream = { await stream.pass() }
        composer.setText("Next")
        let send = Task { await composer.tap() }
        await chatEventually("on its way") { stream.isReached }
        settle.open()
        // The composer has the answer now, and holds the text until the send ends.
        await chatEventually("answered") { composer.state.steers.isEmpty }
        stream.open()
        await send.value
        await chatEventually("back") { composer.state.text == "Also the docs" }
        #expect(composer.state.steers.isEmpty)
        #expect(composer.state.notice == .messagesReturned(isSure: true))
        composer.stop()
    }

    /// The send of the same time fails. Its fact is more important than the one about the returned text.
    @Test func textThatReturnsDuringAFailedSendKeepsTheFactOfTheSend() async {
        let composer = await steered()
        let settle = ChatGate(), stream = ChatGate()
        hold(Self.withdraw, settle) { _ in answer(["s-1"]) }
        server.finish()
        await chatEventually("settles") { settle.isReached }
        hold(FakeTurnServer.root, stream) { _ in (402, .null) }
        composer.setText("Next")
        let send = Task { await composer.tap() }
        await chatEventually("on its way") { stream.isReached }
        settle.open()
        // The composer has the answer now, and holds the text until the send ends.
        await chatEventually("answered") { composer.state.steers.isEmpty }
        stream.open()
        await send.value
        #expect(composer.state.text == "Also the docs\n\nNext")
        #expect(composer.state.notice == .emptyBalance)
        composer.stop()
    }

    /// The end of the turn asks for the message already. A second request could only confuse its answer.
    @Test func aTakeBackDuringTheEndOfTheTurnAsksNothing() async {
        let composer = await steered()
        let gate = ChatGate()
        hold(Self.withdraw, gate) { _ in answer(["s-1"]) }
        server.finish()
        await chatEventually("settles") { gate.isReached }
        let back = Task { await composer.takeBack("s-1") }
        await chatSettle()
        #expect(server.bodies(Self.withdraw).count == 1)
        gate.open()
        await back.value
        await chatEventually("back") { composer.state.text == "Also the docs" }
        #expect(composer.state.notice == .messagesReturned(isSure: true))
        composer.stop()
    }

    /// The turn ends and a new one begins while a take back is on its way.
    @Test func aTakeBackAsksForItsOwnTurn() async {
        let composer = await steered()
        let key = server.sends[0]["steer_key"]
        let gate = ChatGate()
        hold(Self.withdraw, gate) { _ in answer([]) }
        let back = Task { await composer.takeBack("s-1") }
        await chatEventually("on its way") { gate.isReached }
        server.finish()
        await chatEventually("ended") { composer.action == .none(.empty) }
        await write("Next", composer)
        server.routes[Self.withdraw] = { _ in answer(["s-1"]) }
        gate.open()
        await back.value
        await chatEventually("back") { composer.state.steers.isEmpty }
        #expect(composer.state.text == "Also the docs")
        #expect(server.bodies(Self.withdraw).allSatisfy { $0["steer_key"] == key })
        #expect(composer.canStop)
        composer.stop()
    }

    /// The withdraw fails while a new turn streams. Each event of that turn must not ask again.
    @Test func aFailedSettleDoesNotAskWithEachEvent() async {
        let composer = await steered()
        server.routes[Self.withdraw] = { _ in (500, .null) }
        server.finish()
        await chatEventually("asked") { server.bodies(Self.withdraw).count == 1 }
        await write("Next", composer)
        // The end of the turn and the send can each have asked one time.
        var count = 0
        while count != server.bodies(Self.withdraw).count {
            count = server.bodies(Self.withdraw).count
            await chatSettle()
        }
        for word in 0..<20 { server.emit("message_patch", #"{"chunk":"\#(word) "}"#) }
        await chatSettle()
        #expect(server.bodies(Self.withdraw).count == count)
        #expect(composer.state.steers.map(\.id) == ["s-1"])
        server.routes[Self.withdraw] = { _ in answer(["s-1"]) }
        server.finish()
        await chatEventually("back") { composer.state.text == "Also the docs" }
        composer.stop()
    }

    @Test func aLateTakeBackKeepsTheNoticeOfANewerSend() async {
        let composer = await steered()
        let gate = ChatGate()
        hold(Self.withdraw, gate) { _ in (500, .null) }
        let back = Task { await composer.takeBack("s-1") }
        await chatEventually("on its way") { gate.isReached }
        server.finish()
        await chatEventually("ended") { composer.action == .none(.empty) }
        server.fault = .status(402)
        await write("Next", composer)
        #expect(composer.state.notice == .emptyBalance)
        gate.open()
        await back.value
        #expect(composer.state.notice == .emptyBalance)
        composer.stop()
    }

    // MARK: Stop

    /// A read of the chat from before the stop still names the turn. It must not use up the time of the stop.
    @Test func aStopDropsAnOlderReadOfTheChat() async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[FakeTurnServer.root + "/stop"] = { _ in (204, .null) }
        let gate = ChatGate()
        let rows = server.rows
        hold(Self.chatPath, gate) { _ in
            (
                200,
                .object([
                    "id": .string("c-1"), "messages": .array(rows), "has_more": .bool(false),
                    "turn_id": .string("t-1"),
                ])
            )
        }
        let refresh = Task { await composer.chat.refresh() }
        await chatEventually("reads") { gate.isReached }
        await composer.stopTurn()
        gate.open()
        await refresh.value
        await chatEventually("waits") { clock.sleeping == [5] }
        #expect(!composer.chat.state.isWorking)
        composer.stop()
    }

    // MARK: Approvals

    /// The server does not know the question any more, because the web answered. The event comes later.
    @Test(arguments: [
        (#""approved":true"#, ChatApprovalCard.Outcome.answeredElsewhere(approved: true)),
        (#""approved":false,"expired":true"#, .expired),
    ])
    func aCardThatTheServerForgotShowsItsRealEnd(event: String, outcome: ChatApprovalCard.Outcome) async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[Self.confirm] = { _ in (404, .object(["code": .string("agent.approval.unknown_call_id")])) }
        server.emit("pending_approval", #"{"id":"a-1","tool":"exec_command","arguments":{"cmd":"rm"}}"#)
        await chatEventually("asks") { composer.state.approvals.count == 1 }
        await composer.choose(.decline, approval: "a-1")
        // It does not ask again, although the turn did not say yet how it ended.
        #expect(composer.state.approvals[0].phase == .closed(.turnEnded))
        server.emit("message_patch", #"{"chunk":"I go on."}"#)
        await chatSettle()
        #expect(composer.state.approvals[0].phase == .closed(.turnEnded))
        server.emit("approval_resolved", #"{"id":"a-1","tool":"exec_command","scope":"once",\#(event)}"#)
        await chatEventually("told") { composer.state.approvals[0].phase == .closed(outcome) }
        composer.stop()
    }

    @Test func aForgottenCardThatThePersonClosedDoesNotAskAgain() async {
        let composer = await composer()
        await write("Fix the test", composer)
        server.routes[Self.confirm] = { _ in (404, .object(["code": .string("agent.approval.unknown_call_id")])) }
        server.emit("pending_approval", #"{"id":"a-1","tool":"exec_command","arguments":{"cmd":"rm"}}"#)
        await chatEventually("asks") { composer.state.approvals.count == 1 }
        await composer.choose(.decline, approval: "a-1")
        composer.dismissApproval("a-1")
        server.emit("message_patch", #"{"chunk":"I go on."}"#)
        await chatSettle()
        #expect(composer.state.approvals.isEmpty)
        composer.stop()
    }

    // MARK: Compact

    @Test func compactKeepsANoticeOfTheMeantime() async {
        let composer = await composer()
        let gate = ChatGate()
        let path = FakeTurnServer.root + "/compact"
        hold(path, gate) { _ in
            (200, .array([.object(["event": .string("compaction"), "data": .object(["summary": .string("All")])])]))
        }
        let run = Task { await composer.compact() }
        await chatEventually("runs") { gate.isReached }
        composer.add(Array(repeating: ChatFile(name: "a", kind: .image, data: Data()), count: 21))
        gate.open()
        await run.value
        #expect(composer.state.notice == .tooManyFiles(limit: 20))
        composer.stop()
    }
}
