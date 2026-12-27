import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct ChatComposerTests {
    let server = FakeTurnServer()
    let clock = FakeChatClock()

    private func composer(isNew: Bool = false, repeatsSends: Bool = true) async -> ChatComposer {
        let chat =
            isNew
            ? ChatModel(newChat: { server.source($0) }, pace: clock.pace)
            : ChatModel(source: server.source("c-1"), pace: clock.pace)
        if !isNew, server.rows.isEmpty { server.rows = FakeChatBackend.turns(1) }
        let composer = ChatComposer(
            chat: chat, client: server.client(repeatsSends: repeatsSends), locale: { "en" }, timeZone: { "UTC" })
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    private func texts(_ composer: ChatComposer) -> [String] {
        composer.chat.state.rows.compactMap { row in
            switch row.content {
            case let .user(message): message.text
            case let .answer(text): text
            default: nil
            }
        }
    }

    private func write(_ text: String, _ composer: ChatComposer) async {
        composer.setText(text)
        await composer.tap()
    }

    /// Start a turn from this phone.
    private func running(_ text: String = "Fix the test", repeatsSends: Bool = true) async -> ChatComposer {
        let composer = await composer(repeatsSends: repeatsSends)
        await write(text, composer)
        #expect(composer.chat.state.isWorking)
        return composer
    }

    private func ended(_ composer: ChatComposer) async {
        await chatEventually("ended") { composer.chat.state.turnID == nil && !composer.chat.state.isWorking }
    }

    // MARK: Send

    @Test func aSendShowsItsTurnAndEmptiesTheDraft() async {
        let composer = await composer()
        #expect(composer.action == .none(.empty))
        composer.setText("  Fix the test ")
        #expect(composer.action == .send)
        await composer.tap()
        #expect(composer.state.text == "")
        #expect(texts(composer) == ["Question 0", "Answer 0", "Fix the test"])
        #expect(composer.action == .stop)
        server.emit("message_patch", #"{"chunk":"I fix it."}"#)
        await chatEventually("text") { texts(composer).last == "I fix it." }
        server.finish("I fixed it.")
        await ended(composer)
        #expect(texts(composer) == ["Question 0", "Answer 0", "Fix the test", "I fixed it."])
        #expect(composer.action == .none(.empty))

        #expect(
            server.sends == [
                [
                    "user_message": .string("Fix the test"), "conversation_id": .string("c-1"),
                    "client_turn_id": server.sends[0]["client_turn_id"]!, "steer_key": server.sends[0]["steer_key"]!,
                    "trust_mode": .string("supervised"), "detach": .bool(true), "history": .string("stored"),
                    "locale": .string("en"), "timezone": .string("UTC"), "seen_message_id": .integer(2),
                ]
            ])
        composer.stop()
    }

    /// The server took the message, but its answer got lost.
    @Test func aLostReplyGivesOneTurn() async {
        let composer = await composer()
        server.fault = .losesReply
        await write("Fix the test", composer)
        #expect(server.charges == 1)
        #expect(server.sends.count == 2)
        #expect(server.sends[0] == server.sends[1])
        #expect(server.userRows == ["Question 0", "Fix the test"])
        #expect(composer.state.text == "")
        #expect(composer.chat.state.turnID == "t-1")
        composer.stop()
    }

    @Test func aRetryAfterTheNetworkCameBackUsesTheSameID() async {
        let composer = await composer()
        server.isOnline = false
        await write("Fix the test", composer)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.state.text == "Fix the test")
        #expect(composer.action == .send)
        #expect(server.sends.isEmpty)
        server.isOnline = true
        server.fault = .status(503)
        await composer.tap()
        #expect(composer.state.text == "")
        #expect(composer.state.notice == nil)
        #expect(Set(server.sends.map { $0.text("client_turn_id") }).count == 1)
        #expect(server.charges == 1)
        composer.stop()
    }

    /// Until SKY-1714 is live, a second send of one message can start a second paid turn.
    @Test func anOldServerNeverGetsASecondSendByItself() async {
        server.isIdempotent = false
        let composer = await composer(repeatsSends: false)
        server.fault = .losesReply
        await write("Fix the test", composer)
        #expect(server.sends.count == 1)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.state.text == "Fix the test")

        // The tap first asks the stored chat, which has the message.
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        #expect(composer.state.text == "")
        #expect(texts(composer).last == "Fix the test")
        #expect(composer.action == .stop)
        composer.stop()
    }

    @Test func anOldServerGetsASendThatNeverArrivedWithTheNextTap() async {
        server.isIdempotent = false
        let composer = await composer(repeatsSends: false)
        server.fault = .neverArrives
        await write("Fix the test", composer)
        server.isOnline = false
        await composer.tap()
        // Nobody can say whether the message arrived.
        #expect(server.sends.count == 1)
        #expect(composer.state.notice == .notConfirmed)
        server.isOnline = true
        server.routes["/agent/conversations/c-1"] = { _ in (500, .null) }
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(composer.state.notice == .notConfirmed)
        server.routes = [:]
        await composer.tap()
        #expect(server.sends.count == 2)
        #expect(server.charges == 1)
        composer.stop()
    }

    @Test func aDoubleTapSendsOneMessage() async {
        let composer = await composer()
        let gate = ChatGate()
        server.beforeStream = { await gate.pass() }
        composer.setText("Fix the test")
        let first = Task { await composer.tap() }
        await chatEventually("on its way") { gate.isReached }
        #expect(composer.action == .busy)
        // Not awaited: a second send would wait at the gate too, and the test would never end.
        let second = Task { await composer.tap() }
        await chatSettle()
        #expect(server.sends.count == 1)
        // Text of the meantime stays.
        composer.setText("And the docs")
        gate.open()
        await first.value
        await second.value
        #expect(composer.state.text == "And the docs")
        #expect(composer.action == .steer)
        composer.stop()
    }

    @Test func anotherTextIsAnotherMessage() async {
        let composer = await composer()
        server.isOnline = false
        await write("One", composer)
        server.isOnline = true
        server.fault = .status(422)
        await write("One", composer)
        server.fault = .status(422)
        await write("Two", composer)
        #expect(server.sends[0]["client_turn_id"] != server.sends[1]["client_turn_id"])
        #expect(composer.state.notice == .refused(.refused(status: 422, code: nil)))
        #expect(composer.state.text == "Two")
        composer.stop()
    }

    /// A schedule wrote in the chat after its newest message here.
    @Test func newerMessagesLoadAndTheDraftStays() async {
        let composer = await composer()
        server.rows += FakeChatBackend.turns(1, first: 3)
        server.fault = .status(409)
        await write("Fix the test", composer)
        #expect(composer.state.notice == .newerMessages)
        #expect(composer.state.text == "Fix the test")
        #expect(texts(composer) == ["Question 0", "Answer 0", "Question 0", "Answer 0"])
        #expect(server.sends.count == 1)
        await composer.tap()
        #expect(server.sends[1]["seen_message_id"] == .integer(4))
        #expect(server.charges == 1)
        composer.stop()
    }

    @Test func aConflictWithNoNewerMessageSaysOnlyThatItWasRefused() async {
        let composer = await composer()
        server.fault = .status(409)
        await write("Fix the test", composer)
        #expect(composer.state.notice == .refused(.refused(status: 409, code: nil)))
        composer.stop()
    }

    /// The server stored the message, but it ended the turn before the turn's first event.
    @Test(arguments: [true, false]) func aTurnThatEndsBeforeItsFirstEventLeavesNoTurnHere(isNew: Bool) async {
        let composer = await composer(isNew: isNew)
        server.routes[FakeTurnServer.root] = { _ in
            server.rows.append(FakeChatBackend.message(server.rows.count + 1, "user", "Fix the test"))
            return (200, .array([.object(["event": .string("turn_end"), "data": .object([:])])]))
        }
        await write("Fix the test", composer)
        #expect(!composer.chat.state.isWorking)
        #expect(composer.chat.state.turnID == nil)
        #expect(composer.action == .none(.empty))
        #expect(composer.state.notice == (isNew ? .sentBefore : nil))
        #expect(texts(composer).last == (isNew ? nil : "Fix the test"))
        #expect(server.sends.count == 1)
        composer.stop()
    }

    @Test func anEmptyBalanceIsAFact() async {
        let composer = await composer()
        server.fault = .status(402)
        await write("Fix the test", composer)
        #expect(composer.state.notice == .emptyBalance)
        #expect(composer.state.text == "Fix the test")
        composer.stop()
    }

    @Test func theNextTurnsKeepTheOptions() async {
        let composer = await composer()
        let model = ChatModelChoice(
            .object([
                "value": .string("acme/large"), "available": .bool(true), "supports_thinking": .bool(true),
                "reasoning_efforts": .array([.string("low"), .string("high")]),
            ]))
        composer.setEffort("high")
        #expect(composer.state.effort == nil)
        composer.setModel(model)
        composer.setEffort("max")
        #expect(composer.state.effort == nil)
        composer.setEffort("high")
        composer.setTrustMode(.autoAcceptEdits)
        await write("Fix the test", composer)
        #expect(server.sends[0].text("model") == "acme/large")
        #expect(server.sends[0].text("reasoning_effort") == "high")
        #expect(server.sends[0].text("trust_mode") == "auto_accept_edits")
        composer.setModel(nil)
        #expect(composer.state.effort == nil)
        composer.stop()
    }

    /// The app went to the background while the message was on its way.
    @Test func aSendThatIsAcceptedInTheBackgroundShowsAtTheNextStart() async {
        let composer = await composer()
        let gate = ChatGate()
        server.beforeStream = { await gate.pass() }
        composer.setText("Fix the test")
        let send = Task { await composer.tap() }
        await chatEventually("on its way") { gate.isReached }
        composer.stop()
        gate.open()
        await send.value
        #expect(composer.state.text == "")
        #expect(composer.chat.state.connection == .idle)
        server.finish("I fixed it.")
        composer.start()
        await ended(composer)
        #expect(texts(composer).suffix(2) == ["Fix the test", "I fixed it."])
        #expect(server.charges == 1)
        composer.stop()
    }

    // MARK: New chat

    @Test func aNewChatWithNoRepository() async {
        let composer = await composer(isNew: true)
        #expect(composer.isNewChat)
        await write("Hello", composer)
        #expect(server.sends[0]["conversation_id"] == nil)
        #expect(server.sends[0]["workspace"] == nil)
        #expect(server.sends[0]["environment_id"] == nil)
        #expect(server.sends[0]["seen_message_id"] == nil)
        #expect(!composer.isNewChat)
        #expect(composer.chat.state.conversationID == "c-1")
        server.finish("Hi.")
        await ended(composer)
        await write("More", composer)
        #expect(server.sends[1].text("conversation_id") == "c-1")
        #expect(texts(composer) == ["Hello", "Hi.", "More"])
        composer.stop()
    }

    @Test func aNewChatWithARepositoryAndABranchAndAnEnvironment() async {
        let composer = await composer(isNew: true)
        composer.setBranch("dev")
        #expect(composer.state.place.branch == nil)
        composer.setRepository("acme/old")
        composer.setBranch("dev")
        composer.setRepository("acme/app")
        #expect(composer.state.place.branch == nil)
        composer.setBranch("main")
        composer.setEnvironment("env-1")
        await write("Hello", composer)
        #expect(
            server.sends[0]["workspace"]
                == .object([
                    "repo_provider": .string("github"), "repository": .string("acme/app"), "repo_path": .null,
                    "repo_branch": .string("main"),
                ]))
        #expect(server.sends[0].text("environment_id") == "env-1")
        composer.setRepository(nil)
        #expect(composer.state.place.repository == "acme/app")
        server.finish()
        await ended(composer)
        await write("More", composer)
        #expect(server.sends[1]["workspace"] == nil)
        #expect(server.sends[1]["environment_id"] == nil)
        composer.stop()
    }

    /// The first send arrived and its turn is over. The answer then does not name the chat.
    @Test func aNewChatThatIsStoredAlreadyIsNotMadeAgain() async {
        let composer = await composer(isNew: true)
        server.beforeStream = { server.finish("Hi.") }
        server.fault = .losesReply
        await write("Hello", composer)
        #expect(server.charges == 1)
        #expect(composer.state.notice == .sentBefore)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// A new chat on a server that knows no id of a message (before SKY-1714).
    private func lostNewChat(_ fault: FakeTurnServer.Fault) async -> ChatComposer {
        server.isIdempotent = false
        let composer = await composer(isNew: true, repeatsSends: false)
        server.fault = fault
        await write("Hello", composer)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.action == .check)
        #expect(!composer.canSendAgain)
        #expect(server.sends.count == 1)
        return composer
    }

    @Test func aLostNewChatIsFoundAndNotMadeAgain() async {
        server.otherChats = [("old", "2026-12-26T10:00:00Z", "2026-12-27T10:00:00Z", "Hello")]
        let composer = await lostNewChat(.losesReply)
        // Another text changes nothing about the lost message.
        composer.setText("And this")
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        #expect(composer.chat.state.conversationID == "c-1")
        #expect(texts(composer) == ["Hello"])
        #expect(composer.state.text == "And this")
        #expect(composer.state.notice == nil)
        #expect(composer.action == .steer)
        server.finish("Hi.")
        await ended(composer)
        #expect(texts(composer) == ["Hello", "Hi."])
        composer.stop()
    }

    @Test func aLostNewChatGoesAgainOnlyWithItsOwnAction() async {
        let composer = await lostNewChat(.neverArrives)
        await composer.sendAgain()
        #expect(server.sends.count == 1)
        for _ in 0..<3 {
            await composer.tap()
            #expect(composer.state.notice == .notFound)
            #expect(composer.state.text == "Hello")
            #expect(composer.canSendAgain)
            // The words beside "send again" say it.
            #expect(composer.shownNotice == nil)
        }
        #expect(server.sends.count == 1)
        await composer.sendAgain()
        #expect(server.sends.count == 2)
        #expect(server.sends[0] == server.sends[1])
        #expect(server.charges == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// The first send was slow, and it arrives after the look.
    @Test func sendAgainLooksOneMoreTime() async {
        let composer = await lostNewChat(.neverArrives)
        await composer.tap()
        #expect(composer.canSendAgain)
        server.startElsewhere("Hello")
        await composer.sendAgain()
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        #expect(composer.chat.state.conversationID == "c-1")
        composer.stop()
    }

    @Test func aLookWithNoAnswerSendsNothing() async {
        let composer = await lostNewChat(.losesReply)
        server.isOnline = false
        await composer.tap()
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.shownNotice == .notConfirmed)
        #expect(!composer.canSendAgain)
        server.isOnline = true
        // The list works, but the chat in it does not load.
        server.routes["/agent/conversations/c-1"] = { _ in (500, .null) }
        await composer.tap()
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.state.text == "Hello")
        #expect(server.sends.count == 1)
        composer.stop()
    }

    /// A wrong match would hide a message that never arrived.
    @Test func aChatThatOnlyLooksLikeTheLostOneIsNoProof() async {
        server.otherChats = [("known", "2026-12-26T10:00:00Z", "2026-12-27T10:00:00Z", "Hello")]
        let composer = await lostNewChat(.neverArrives)
        server.otherChats += [
            // It was not on the first page of the list before.
            ("old", "2026-12-25T10:00:00Z", "2026-12-27T10:09:00Z", "Hello"),
            ("other", "2026-12-27T10:06:00Z", "2026-12-27T10:06:00Z", "Hello there"),
        ]
        await composer.tap()
        #expect(composer.state.notice == .notFound)
        // One of these two is from another device, and nobody can say which one.
        server.otherChats += ["a", "b"].map { ($0, "2026-12-27T10:07:00Z", "2026-12-27T10:07:00Z", "Hello") }
        await composer.tap()
        #expect(composer.state.notice == .notFound)
        #expect(composer.chat.state.conversationID == nil)
        #expect(composer.state.text == "Hello")
        #expect(server.sends.count == 1)
        composer.stop()
    }

    @Test func aNewChatThatDidNotLeaveThePhoneSaysSo() async {
        let composer = await composer(isNew: true, repeatsSends: false)
        server.isOnline = false
        await write("Hello", composer)
        #expect(composer.state.notice == .notSent(.unreachable))
        #expect(composer.action == .send)
        server.isOnline = true
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(server.charges == 1)
        composer.stop()
    }

    // MARK: Stop

    @Test func aStopEndsTheTurnHere() async {
        let composer = await running()
        server.emit("message_patch", #"{"chunk":"I start"}"#)
        await chatEventually("text") { texts(composer).last == "I start" }
        server.routes[FakeTurnServer.root + "/stop"] = { _ in (204, .null) }
        await composer.tap()
        #expect(
            server.bodies(FakeTurnServer.root + "/stop") == [["steer_key": server.sends[0]["steer_key"]!]])
        #expect(!composer.chat.state.isWorking)
        #expect(composer.action == .none(.empty))
        // The server still ends it, and the chat does not start it again.
        await chatEventually("waits") { clock.sleeping == [5] }
        #expect(!composer.chat.state.isWorking)
        server.finish("I start", isStop: true)
        clock.wake()
        await chatEventually("quiet") { clock.sleeping == [15] }
        #expect(texts(composer).suffix(2) == ["Fix the test", "I start"])
        composer.stop()
    }

    @Test func aTurnThatDoesNotStopShowsAgain() async {
        let composer = await running()
        server.routes[FakeTurnServer.root + "/stop"] = { _ in (204, .null) }
        await composer.stopTurn()
        await chatEventually("waits") { clock.sleeping == [5] }
        clock.wake()
        await chatEventually("again") { composer.chat.state.isWorking }
        // The person can stop it again.
        #expect(composer.action == .stop)
        // The first stop works late.
        server.finish("I start", isStop: true)
        await chatEventually("over") { composer.action == .none(.empty) && clock.sleeping == [15] }
        #expect(texts(composer).suffix(2) == ["Fix the test", "I start"])
        composer.stop()
    }

    @Test func aFailedStopLeavesTheTurn() async {
        let composer = await running()
        server.routes[FakeTurnServer.root + "/stop"] = { _ in throw FakeTurnServer.Lost() }
        await composer.tap()
        #expect(composer.state.notice == .stopFailed(.unreachable))
        #expect(composer.chat.state.isWorking)
        #expect(composer.action == .stop)
        composer.stop()
    }

    @Test func aTurnOfAnotherDeviceHasNoKeyHere() async {
        server.rows = FakeChatBackend.turns(1)
        server.startElsewhere("From the web")
        let composer = await composer()
        await chatEventually("live") { composer.chat.state.isWorking }
        composer.setText("Also the docs")
        #expect(composer.action == .none(.turnOfAnotherDevice))
        #expect(!composer.canStop)
        await composer.tap()
        #expect(server.sends.isEmpty)
        composer.stop()
    }

    // MARK: Steer

    private func steering(_ composer: ChatComposer, _ texts: String...) async {
        var count = 0
        server.routes[FakeTurnServer.steerPath] = { _ in
            count += 1
            return (200, .object(["id": .string("s-\(count)")]))
        }
        for text in texts { await write(text, composer) }
    }

    @Test func aSteerWaitsUntilTheAgentReadsIt() async {
        let composer = await running()
        await steering(composer, "Also the docs")
        #expect(composer.state.text == "")
        #expect(composer.state.steers.map(\.text) == ["Also the docs"])
        #expect(server.bodies(FakeTurnServer.steerPath)[0]["steer_key"] == server.sends[0]["steer_key"])
        server.emit("steer_applied", #"{"ids":["s-1"],"text":"Also the docs","message_id":9}"#)
        await chatEventually("read") { composer.state.steers.isEmpty }
        #expect(texts(composer).last == "Also the docs")
        composer.stop()
    }

    @Test func aSteerThatIsReadBeforeItsAnswerDoesNotWait() async {
        let composer = await running()
        server.routes[FakeTurnServer.steerPath] = { _ in
            server.emit("steer_applied", #"{"ids":["s-1"],"text":"Also the docs"}"#)
            await chatEventually("read") { texts(composer).last == "Also the docs" }
            return (200, .object(["id": .string("s-1")]))
        }
        await write("Also the docs", composer)
        #expect(composer.state.steers.isEmpty)
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test func aSteerWithNoAnswerStaysInTheDraftUntilTheAgentReadsIt() async {
        let composer = await running()
        server.routes[FakeTurnServer.steerPath] = { _ in throw FakeTurnServer.Lost() }
        await write("Also the docs", composer)
        #expect(composer.state.text == "Also the docs")
        #expect(composer.state.notice == .notConfirmed)
        #expect(server.bodies(FakeTurnServer.steerPath).count == 1)
        server.emit("steer_applied", #"{"ids":["s-1"],"text":"Also the docs"}"#)
        await chatEventually("read") { composer.state.text.isEmpty }
        #expect(composer.state.notice == nil)
        composer.stop()
    }

    @Test func anUnreadMessageComesBack() async {
        let composer = await running()
        await steering(composer, "Also the docs")
        composer.setText("New")
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in
            (200, .object(["ids": .array([.string("s-1")]), "delivered": .array([])]))
        }
        await composer.takeBack("s-1")
        #expect(composer.state.steers.isEmpty)
        #expect(composer.state.text == "Also the docs\n\nNew")
        #expect(
            server.bodies(FakeTurnServer.steerPath + "/withdraw") == [
                ["steer_key": server.sends[0]["steer_key"]!, "ids": .array([.string("s-1")])]
            ])
        composer.stop()
    }

    /// The agent read the message just before the person took it back. The event can come first or last.
    @Test(arguments: [true, false])
    func aMessageThatTheAgentReadDoesNotComeBack(eventIsFirst: Bool) async {
        let composer = await running()
        await steering(composer, "Also the docs")
        let event = #"{"ids":["s-1"],"text":"Also the docs"}"#
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in
            if eventIsFirst {
                server.emit("steer_applied", event)
                await chatEventually("read") { composer.state.steers.isEmpty }
            }
            return (200, .object(["ids": .array([]), "delivered": .array([.string("s-1")])]))
        }
        await composer.takeBack("s-1")
        if !eventIsFirst { server.emit("steer_applied", event) }
        await chatEventually("in the chat") { texts(composer).last == "Also the docs" }
        #expect(composer.state.notice == .alreadyRead)
        #expect(composer.state.steers.isEmpty)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// The first take back got no answer. Then the server knows nothing: it took the message back at the first
    /// request, or the agent takes it now. The message must not go to the draft and to the agent.
    @Test(arguments: [true, false])
    func aTakeBackThatNobodyCanConfirmLeavesTheMessage(agentReadsIt: Bool) async {
        let composer = await running()
        await steering(composer, "Also the docs")
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in throw FakeTurnServer.Lost() }
        await composer.takeBack("s-1")
        #expect(composer.state.notice == .takeBackFailed(.unreachable))
        #expect(composer.state.steers.count == 1)
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in
            (200, .object(["ids": .array([]), "delivered": .array([])]))
        }
        await composer.takeBack("s-1")
        #expect(composer.state.notice == .takeBackNotSure)
        #expect(composer.state.text == "")
        #expect(composer.state.steers.map(\.isTakingBack) == [false])
        if agentReadsIt { server.emit("steer_applied", #"{"ids":["s-1"],"text":"Also the docs"}"#) }
        server.finish()
        await chatEventually("settled") { composer.state.steers.isEmpty && composer.chat.state.turnID == nil }
        await chatSettle()
        #expect(composer.state.text == (agentReadsIt ? "" : "Also the docs"))
        composer.stop()
    }

    /// The turn ended first. No message starts a new paid turn without a tap.
    @Test func unreadMessagesReturnWhenTheTurnEnds() async {
        let composer = await running()
        await steering(composer, "One", "Two", "Three")
        composer.setText("Draft")
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in
            (200, .object(["ids": .array([.string("s-2")]), "delivered": .array([.string("s-1")])]))
        }
        server.finish()
        await chatEventually("back") { composer.state.steers.isEmpty }
        // Nobody knows about the third one.
        #expect(composer.state.text == "Two\n\nThree\n\nDraft")
        #expect(composer.state.notice == .messagesReturned(isSure: false))
        #expect(server.sends.count == 1)
        #expect(composer.action == .send)
        composer.stop()
    }

    @Test func aRefusedSteerKeepsTheDraft() async {
        let composer = await running()
        server.routes[FakeTurnServer.steerPath] = { _ in
            (429, .object(["code": .string("agent.steer_pending_full")]))
        }
        await write("Also the docs", composer)
        #expect(composer.state.notice == .refused(.refused(status: 429, code: "agent.steer_pending_full")))
        #expect(composer.state.text == "Also the docs")
        composer.setText(String(repeating: "a", count: 20_001))
        #expect(composer.action == .none(.tooLong(limit: 20_000)))
        composer.stop()
    }

    // MARK: Approvals

    private static let confirm = FakeTurnServer.root + "/confirm"
    private static let ask = #"{"id":"a-1","tool":"exec_command","arguments":{"cmd":"rm -r build"},"chat_rule":true}"#

    private func asking(_ data: String = ask) async -> ChatComposer {
        let composer = await running()
        server.routes[Self.confirm] = { _ in (200, .object(["resolved": .bool(true)])) }
        server.emit("tool_start", #"{"id":"a-1","tool":"exec_command","arguments":{}}"#)
        server.emit("pending_approval", data)
        await chatEventually("asks") { composer.state.approvals.count == 1 }
        return composer
    }

    private func resolve(_ approved: Bool, _ more: String = "") {
        server.emit(
            "approval_resolved", #"{"id":"a-1","tool":"exec_command","approved":\#(approved),"scope":"once"\#(more)}"#)
    }

    @Test func aDoubleTapOnApproveSendsOneAnswer() async {
        let composer = await asking()
        let gate = ChatGate()
        server.routes[Self.confirm] = { _ in
            await gate.pass()
            return (200, .object(["resolved": .bool(true)]))
        }
        let first = Task { await composer.choose(.once, approval: "a-1") }
        await chatEventually("on its way") { gate.isReached }
        // Not awaited: a second answer would wait at the gate too, and the test would never end.
        let more = [ChatApprovalChoice.once, .decline].map { choice in
            Task { await composer.choose(choice, approval: "a-1") }
        }
        await chatSettle()
        #expect(server.bodies(Self.confirm).count == 1, "each tap sent an answer")
        gate.open()
        await first.value
        for tap in more { await tap.value }
        #expect(composer.state.approvals[0].phase == .sent(.once))
        await composer.choose(.once, approval: "a-1")
        #expect(
            server.bodies(Self.confirm) == [
                ["call_id": .string("a-1"), "approved": .bool(true), "scope": .string("once")]
            ])
        resolve(true)
        await chatEventually("taken") { composer.state.approvals.isEmpty }
        composer.stop()
    }

    /// A double tap on "for this chat" must not allow the tool for the whole chat.
    @Test func anAnswerForTheChatNeedsASecondTap() async {
        let composer = await asking()
        await composer.choose(.forChat, approval: "a-1")
        await composer.choose(.forChat, approval: "a-1")
        #expect(composer.state.approvals[0].phase == .confirming(.forChat))
        #expect(server.bodies(Self.confirm).isEmpty)
        composer.cancelConfirmation("a-1")
        await composer.confirmApproval("a-1")
        #expect(server.bodies(Self.confirm).isEmpty)
        await composer.choose(.forChat, approval: "a-1")
        await composer.confirmApproval("a-1")
        #expect(server.bodies(Self.confirm).map { $0.text("scope") } == ["conversation"])
        server.emit(
            "approval_resolved", #"{"id":"a-1","tool":"exec_command","approved":true,"scope":"conversation"}"#)
        await chatEventually("taken") { composer.state.approvals.isEmpty }
        server.finish()
        await ended(composer)
        // The next turn tells the server about the rule.
        await write("Go on", composer)
        #expect(server.sends[1]["chat_allowed_tools"] == .array([.string("exec_command")]))
        composer.stop()
    }

    @Test func anExpiredApprovalSaysSo() async {
        let composer = await asking()
        resolve(false, #","expired":true"#)
        await chatEventually("expired") { composer.state.approvals[0].phase == .closed(.expired) }
        await composer.choose(.once, approval: "a-1")
        #expect(server.bodies(Self.confirm).isEmpty)
        composer.dismissApproval("a-1")
        #expect(composer.state.approvals.isEmpty)
        composer.stop()
    }

    @Test func anAnswerOnTheWebClosesTheCard() async {
        let composer = await asking()
        resolve(true)
        await chatEventually("elsewhere") {
            composer.state.approvals[0].phase == .closed(.answeredElsewhere(approved: true))
        }
        composer.stop()
    }

    /// The web's no was faster than this phone's yes. The server takes both requests.
    @Test func theTurnSaysWhichAnswerItTook() async {
        let composer = await asking()
        await composer.choose(.once, approval: "a-1")
        resolve(false)
        await chatEventually("elsewhere") {
            composer.state.approvals[0].phase == .closed(.answeredElsewhere(approved: false))
        }
        composer.stop()
    }

    @Test func aFailedAnswerCanGoAgain() async {
        let composer = await asking()
        server.routes[Self.confirm] = { _ in throw FakeTurnServer.Lost() }
        await composer.choose(.once, approval: "a-1")
        #expect(composer.state.approvals[0].phase == .failed(.unreachable))
        server.routes[Self.confirm] = { _ in (200, .object(["resolved": .bool(true)])) }
        await composer.choose(.decline, approval: "a-1", note: " Keep it ")
        #expect(server.bodies(Self.confirm)[1].text("note") == "Keep it")
        // The first answer arrived after all.
        resolve(true)
        await chatEventually("told") { composer.state.approvals[0].phase == .closed(.answered(approved: true)) }
        composer.stop()
    }

    @Test func aTurnThatEndsClosesItsCard() async {
        let composer = await asking()
        server.finish()
        await chatEventually("closed") { composer.state.approvals[0].phase == .closed(.turnEnded) }
        composer.stop()
    }

    @Test func aLongNoteIsNotCutInSilence() async {
        let composer = await asking()
        await composer.choose(.decline, approval: "a-1", note: String(repeating: "a", count: 501))
        #expect(composer.state.notice == .noteTooLong(limit: 500))
        #expect(server.bodies(Self.confirm).isEmpty)
        #expect(composer.state.approvals[0].phase == .open)
        composer.stop()
    }

    // MARK: Question

    private static let asked = #"""
        {"id":"q-1","tool":"ask_user","status":"ok","result":{"title":"Database","questions":[
        {"question":"Which database?","header":"Store","multiSelect":false,"options":[
        {"label":"Postgres (Recommended)","description":"One server"},{"label":"SQLite","description":""}]},
        {"question":"Which checks? \u05d1\u05d3\u05d9\u05e7\u05d4","header":"Checks","multiSelect":true,"options":[
        {"label":"Unit","description":""},{"label":"Lint","description":""}]}]}}
        """#

    private func questioned(repeatsSends: Bool = true) async -> ChatComposer {
        let composer = await running(repeatsSends: repeatsSends)
        server.emit("tool_start", #"{"id":"q-1","tool":"ask_user","arguments":{}}"#)
        server.emit("tool_end", Self.asked)
        await chatSettle()
        #expect(composer.state.question == nil)
        let call = try! JSONDecoder().decode(ChatJSON.self, from: Data(Self.asked.utf8)).object!
        server.finish(
            "Please choose.",
            tools: [
                .object([
                    "id": .string("q-1"), "tool": .string("ask_user"), "status": .string("done"),
                    "payload": .object(["result": call["result"]!]),
                ])
            ])
        await chatEventually("asks") { composer.state.question != nil }
        return composer
    }

    @Test func theAnswersGoAsTheNextMessage() async throws {
        let composer = await questioned()
        #expect(composer.state.question?.asked.title == "Database")
        #expect(composer.action == .none(.empty))
        composer.pick("SQLite", question: 0)
        composer.pick("Postgres (Recommended)", question: 0)
        composer.pick("Lint", question: 1)
        composer.pick("Unit", question: 1)
        composer.answer("ruff", question: 1)
        #expect(composer.state.question?.isComplete == true)
        // The stored copy of the turn does not take the picks.
        await composer.chat.refresh()
        #expect(composer.state.question?.isComplete == true)
        composer.setText("Be quick")
        server.fault = .status(402)
        await composer.tap()
        #expect(composer.state.question?.isComplete == true)
        await composer.tap()
        let message = try #require(server.sends[1].text("user_message"))
        #expect(
            message == #"User has answered your questions: "Which database?"="Postgres (Recommended)", "#
                + #""Which checks? בדיקה"="Unit, Lint, ruff". You can now continue with the user's answers in mind."#
                + "\n\nBe quick")
        let scalars = Array(message.unicodeScalars)
        let parts = try #require(server.sends[1]["model_parts"]?.array).map { part -> String in
            var text = String.UnicodeScalarView()
            text.append(contentsOf: scalars[part.array![0].int!..<part.array![1].int!])
            return String(text)
        }
        #expect(parts == ["Which database?", "Postgres (Recommended)", "Which checks? בדיקה", "Unit", "Lint"])
        #expect(composer.state.question == nil)
        #expect(composer.state.text == "")
        #expect(server.bodies(FakeTurnServer.root + "/input").isEmpty)
        composer.stop()
    }

    @Test func freeTextAloneAndADeclineAreMessagesToo() async {
        let composer = await questioned()
        composer.setText("Something else")
        await composer.tap()
        #expect(server.sends[1].text("user_message") == "Something else")
        #expect(server.sends[1]["model_parts"] == nil)
        composer.stop()

        let other = ChatComposerTests()
        let second = await other.questioned()
        second.setText("My draft")
        await second.declineQuestion()
        #expect(other.server.sends[1].text("user_message") == "User declined to answer questions")
        #expect(second.state.text == "My draft")
        second.stop()
    }

    // MARK: A lost message and another send

    /// What the person does while nobody knows whether "My draft" arrived.
    enum Between: CaseIterable, Sendable { case decline, declineIsRefused, sendLastAgain, anotherText, compact }

    /// A question waits, and the message "My draft" got no answer.
    private func lostDraft(_ fault: FakeTurnServer.Fault) async -> ChatComposer {
        server.isIdempotent = false
        let composer = await questioned(repeatsSends: false)
        // The load at the end of the turn must not find the message by itself.
        await composer.chat.refresh()
        server.fault = fault
        await write("My draft", composer)
        #expect(composer.state.notice == .notConfirmed)
        #expect(composer.holdsWork)
        return composer
    }

    private func act(_ between: Between, _ composer: ChatComposer) async {
        switch between {
        case .decline: await composer.declineQuestion()
        case .declineIsRefused:
            server.fault = .status(409)
            await composer.declineQuestion()
        case .sendLastAgain: await composer.sendLastAgain()
        case .anotherText: await write("Another text", composer)
        case .compact:
            server.routes[Self.compactPath] = compacting("[]")
            await composer.compact()
        }
        if server.turnID != nil {
            server.finish()
            await ended(composer)
        }
    }

    private var draftSends: [[String: ChatJSON]] {
        server.sends.filter { $0.text("user_message") == "My draft" }
    }

    @Test(arguments: Between.allCases) func aLostMessageThatArrivesLaterIsNotSentAgain(_ between: Between) async {
        let composer = await lostDraft(.neverArrives)
        await act(between, composer)
        #expect(composer.holdsWork)
        composer.setText("My draft")
        server.startElsewhere("My draft")
        server.finish()
        let charges = server.charges
        await composer.tap()
        #expect(draftSends.count == 1)
        #expect(server.charges == charges)
        #expect(composer.state.text == "")
        #expect(!composer.holdsWork)
        composer.stop()
    }

    @Test(arguments: Between.allCases) func aLostMessageKeepsItsID(_ between: Between) async {
        let composer = await lostDraft(.neverArrives)
        await act(between, composer)
        await write("My draft", composer)
        #expect(draftSends.count == 2)
        #expect(Set(draftSends.map { $0.text("client_turn_id") }).count == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// The person must see the turn of the lost message first. The other send would be a second paid turn.
    @Test(arguments: Between.allCases) func anotherSendLooksForTheLostMessage(_ between: Between) async {
        let composer = await lostDraft(.losesReply)
        server.finish("Here it is.")
        #expect(server.charges == 2)
        await act(between, composer)
        #expect(server.charges == 2)
        #expect(texts(composer).suffix(2) == ["My draft", "Here it is."])
        #expect(composer.state.text == (between == .anotherText ? "Another text" : ""))
        #expect(composer.state.notice != .notConfirmed)
        if between == .anotherText {
            await composer.tap()
            #expect(server.charges == 3)
            #expect(composer.state.text == "")
        }
        composer.stop()
    }

    @Test func aLostMessageThatWentAsASteerAndCameBackIsNotSentAgain() async {
        let composer = await lostDraft(.neverArrives)
        await composer.declineQuestion()
        server.routes[FakeTurnServer.steerPath] = { _ in (200, .object(["id": .string("s-1")])) }
        server.routes[FakeTurnServer.steerPath + "/withdraw"] = { _ in
            (200, .object(["ids": .array([.string("s-1")]), "delivered": .array([])]))
        }
        #expect(composer.action == .steer)
        await composer.tap()
        #expect(composer.state.text == "")
        server.finish()
        await chatEventually("back") { composer.state.text == "My draft" && composer.action == .send }
        server.startElsewhere("My draft")
        server.finish()
        await composer.tap()
        #expect(draftSends.count == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test func twoLostMessagesKeepTheirIDs() async {
        let composer = await lostDraft(.neverArrives)
        server.fault = .neverArrives
        await write("Another text", composer)
        await write("My draft", composer)
        #expect(draftSends.count == 2)
        #expect(Set(draftSends.map { $0.text("client_turn_id") }).count == 1)
        server.finish()
        await ended(composer)
        composer.setText("Another text")
        server.startElsewhere("Another text")
        server.finish()
        await composer.tap()
        #expect(server.sends.filter { $0.text("user_message") == "Another text" }.count == 1)
        composer.stop()
    }

    /// The same words with another photo are another message.
    @Test func aPhotoThatIsNotTheLostOneStaysInTheDraft() async {
        let composer = await lostDraft(.neverArrives)
        storing(composer)
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        await chatEventually("stored") { composer.action == .send }
        server.fault = .neverArrives
        await composer.tap()
        server.startElsewhere("My draft")
        server.finish()
        await composer.chat.refresh()
        #expect(composer.state.text == "My draft")
        #expect(composer.state.files.count == 1)
        composer.stop()
    }

    /// A load that waits for its first moment must not take the place of the load that looks for the message.
    @Test func aLookDuringAnotherLoadFindsTheLostMessage() async {
        let composer = await lostDraft(.neverArrives)
        server.startElsewhere("My draft")
        server.finish()
        composer.stop()
        // The load of this start did not begin yet at the tap.
        composer.start()
        await composer.tap()
        #expect(draftSends.count == 1)
        #expect(server.charges == 2)
        #expect(composer.state.text == "")
        composer.stop()
    }

    /// The lost message is stored before a newer one of this phone. The screen keeps the newer turn as it is and
    /// does not show the lost message yet, but the server's answer has it.
    @Test func aLostMessageBeforeANewerTurnIsFound() async {
        let composer = await lostDraft(.neverArrives)
        let place = server.rows.count
        server.rows.append(FakeChatBackend.message(place + 1, "assistant", "A note"))
        await write("Another text", composer)
        #expect(server.turnID != nil)
        server.rows[place] = FakeChatBackend.message(place + 1, "user", "My draft")
        server.finish()
        // The load at the end of the turn fails.
        server.isOnline = false
        await ended(composer)
        await chatEventually("failed") { composer.chat.state.isOffline }
        server.isOnline = true
        await write("My draft", composer)
        #expect(draftSends.count == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test func eachLostNewChatIsLookedFor() async {
        let composer = await lostNewChat(.neverArrives)
        await composer.tap()
        composer.setText("Another text")
        server.fault = .neverArrives
        await composer.sendAgain()
        #expect(server.sends.count == 2)
        server.otherChats = [("late", "2026-12-26T10:00:00Z", "2026-12-26T10:00:00Z", "Hello")]
        composer.setText("Hello")
        #expect(composer.action == .check)
        #expect(!composer.canSendAgain)
        await composer.tap()
        #expect(server.sends.count == 2)
        #expect(composer.chat.state.conversationID == "late")
        #expect(composer.state.text == "")
        composer.stop()
    }

    // MARK: Files

    private static let jpeg = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Data(count: 20)

    private func storing(_ composer: ChatComposer) {
        var count = 0
        server.routes["/agent/media"] = { _ in
            count += 1
            let isDocument = String(decoding: server.uploads.last!, as: UTF8.self).contains("name=\"original\"")
            return (
                201,
                .object([
                    "id": .string("m-\(count)"), "name": .string("notes.md"),
                    "kind": .string(isDocument ? "document" : "image"),
                ])
            )
        }
    }

    @Test func aPhotoAndADocumentGoWithTheMessage() async throws {
        let composer = await composer()
        storing(composer)
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        #expect(composer.action == .none(.uploading))
        await chatEventually("stored") { composer.action == .send }
        composer.add([ChatFile(name: "no<tes\".md", kind: .document, data: Data("# Hi".utf8))])
        await chatEventually("both") { composer.action == .send }
        await write("Read it", composer)
        let sent = server.sends[0]
        #expect(sent["media_ids"] == .array([.string("m-1"), .string("m-2")]))
        let card = try #require(sent["media_cards"]?.object?["m-2"]?.string)
        #expect(
            sent.text("user_message")
                == "Read it\n\n<attached_file name=\"no_tes.md\" id=\"\(card)\">\npath: attachments/m-2/notes.md\n"
                + "</attached_file>")
        #expect(composer.state.files.isEmpty)
        let upload = String(decoding: server.uploads[1], as: UTF8.self)
        #expect(upload.contains("name=\"name\"\r\n\r\nno<tes.md\r\n"))
        #expect(upload.contains("filename=\"no<tes.md\""))
        guard case let .user(row)? = composer.chat.state.turnRows.first?.content else {
            Issue.record("no message")
            return
        }
        #expect(row.media.map(\.id) == ["m-1", "m-2"])
        composer.stop()
    }

    @Test func theLimitsAreTwentyFilesAndTwentyMegabytes() async {
        let composer = await composer()
        storing(composer)
        let file = ChatFile(name: "a.txt", kind: .document, data: Data("a".utf8))
        composer.add(Array(repeating: file, count: 21))
        #expect(composer.state.files.count == 20)
        #expect(composer.state.notice == .tooManyFiles(limit: 20))
        for file in composer.state.files { composer.removeFile(file.id) }

        let limit = 20 * 1024 * 1024
        composer.add([
            ChatFile(name: "fits.bin", kind: .document, data: Data(count: limit)),
            ChatFile(name: "large.bin", kind: .document, data: Data(count: limit + 1)),
            ChatFile(name: "large.jpg", kind: .image, data: Self.jpeg + Data(count: 3 * 1024 * 1024)),
            ChatFile(name: "photo.heic", kind: .image, data: Data(count: 4) + Data("ftypheic".utf8)),
        ])
        #expect(
            composer.state.files.map(\.status) == [
                .uploading, .failed(.tooLarge(limit: limit)), .failed(.tooLarge(limit: 3 * 1024 * 1024)),
                .failed(.unsupported),
            ])
        await chatEventually("stored") { composer.state.files[0].status == .ready }
        #expect(composer.action == .none(.failedFile))
        for file in composer.state.files.dropFirst() { composer.removeFile(file.id) }
        #expect(composer.action == .send)
        composer.stop()
    }

    @Test func aFailedUploadCanGoAgain() async {
        let composer = await composer()
        server.routes["/agent/media"] = { _ in throw FakeTurnServer.Lost() }
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        await chatEventually("failed") { composer.state.files[0].status == .failed(.failed(.unreachable)) }
        #expect(composer.action == .none(.failedFile))
        storing(composer)
        composer.retryUpload(composer.state.files[0].id)
        await chatEventually("stored") { composer.action == .send }
        server.routes["/agent/media"] = { _ in (409, .object(["code": .string("quota.storage")])) }
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        await chatEventually("full") { composer.state.files[1].status == .failed(.storageFull) }
        #expect(!composer.state.files[1].canRetry)
        composer.stop()
    }

    @Test func aFileThatIsRemovedWhileItUploadsIsDeleted() async {
        let composer = await composer()
        let gate = ChatGate()
        server.routes["/agent/media"] = { _ in
            await gate.pass()
            return (201, .object(["id": .string("m-9"), "name": .string("a"), "kind": .string("image")]))
        }
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        await chatEventually("on its way") { gate.isReached }
        composer.removeFile(composer.state.files[0].id)
        gate.open()
        await chatEventually("deleted") { server.requests.contains { $0.path == "DELETE /agent/media/m-9" } }
        #expect(composer.state.files.isEmpty)
        composer.stop()
    }

    @Test func filesWaitForTheEndOfTheTurn() async {
        let composer = await running()
        storing(composer)
        composer.add([ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)])
        await chatEventually("stored") { composer.state.files[0].status == .ready }
        #expect(composer.action == .none(.filesDuringTurn))
        #expect(composer.canStop)
        composer.stop()
    }

    /// The app reads or writes the file first. The message waits for it.
    @Test func aReservedFileBlocksTheMessageUntilItsBytesCome() async throws {
        let composer = await composer()
        storing(composer)
        composer.setText("Look")
        let first = try #require(composer.reserve("photo.jpg", .image))
        let second = try #require(composer.reserve("photo-2.jpg", .image))
        let gone = try #require(composer.reserve("photo-3.jpg", .image))
        #expect(composer.action == .none(.uploading))
        composer.removeFile(gone)
        composer.fill(gone, .success(ChatFile(name: "photo-3.jpg", kind: .image, data: Self.jpeg)))
        composer.fill(second, .failure(.unsupported))
        composer.fill(first, .success(ChatFile(name: "photo.jpg", kind: .image, data: Self.jpeg)))
        await chatEventually("stored") { composer.state.files.map(\.status) == [.ready, .failed(.unsupported)] }
        // Bytes that come two times change nothing.
        composer.fill(first, .failure(.unsupported))
        #expect(composer.state.files[0].status == .ready)
        #expect(server.uploads.count == 1)
        #expect(composer.state.files[0].byteCount == Self.jpeg.count)
        composer.stop()
    }

    // MARK: Names of files

    /// The names that the server got, in the order of the uploads.
    private var uploadedNames: [String] {
        server.uploads.map { data in
            let text = String(decoding: data, as: UTF8.self)
            let start = text.range(of: "name=\"name\"\r\n\r\n")!.upperBound
            return String(text[start...].prefix { $0 != "\r\n" })
        }
    }

    /// Adds files one after the other, as the app does: it reads each one after it has its place.
    private func pick(_ files: [(name: String, kind: ChatFile.Kind)], _ composer: ChatComposer) async {
        for (name, kind) in files {
            let id = composer.reserve(name, kind)!
            let shown = composer.state.files.last!.name
            composer.fill(id, .success(ChatFile(name: name, kind: kind, data: Self.jpeg)))
            #expect(composer.state.files.last?.name == shown)
            await chatEventually("stored") { composer.state.files.last?.status == .ready }
        }
    }

    @Test(arguments: [
        ([("IMG_1.HEIC", .image), ("img_1.png", .image)], ["IMG_1.jpg", "img_1-2.jpg"]),
        ([("image.png", .image), ("image.png", .image), ("image.png", .image)],
         ["image.jpg", "image-2.jpg", "image-3.jpg"]),
        ([("photo-1", .image), ("photo-1.png", .image)], ["photo-1.jpg", "photo-1-2.jpg"]),
        ([("notes.md", .document), ("Notes.md", .document)], ["notes.md", "Notes-2.md"]),
        ([("Makefile", .document), ("Makefile", .document)], ["Makefile", "Makefile-2"]),
        // Equal after the cleaning.
        ([("a\"b.md", .document), ("ab.md", .document), ("x/a\u{7F}b.md", .document)],
         ["ab.md", "ab-2.md", "ab-3.md"]),
        ([("\"\"", .document), ("/", .document), ("\n", .image)], ["file", "file-2", "file.jpg"]),
        // The server cuts a name after 200 bytes. A Hebrew letter has two.
        ([(String(repeating: "\u{05D0}", count: 120) + ".md", .document),
          (String(repeating: "\u{05D0}", count: 120) + ".md", .document)],
         [String(repeating: "\u{05D0}", count: 98) + ".md", String(repeating: "\u{05D0}", count: 97) + "-2.md"]),
        // A name with a number can be there already.
        ([("a-2.md", .document), ("a.md", .document), ("a.md", .document)], ["a-2.md", "a.md", "a-3.md"]),
    ] as [([(name: String, kind: ChatFile.Kind)], [String])])
    func eachFileGoesUnderItsOwnShownName(_ files: [(name: String, kind: ChatFile.Kind)], _ names: [String]) async {
        let composer = await composer()
        storing(composer)
        await pick(files, composer)
        #expect(composer.state.files.map(\.name) == names)
        #expect(uploadedNames == names)
        composer.stop()
    }

    @Test func theNameOfARemovedFileIsFree() async {
        let composer = await composer()
        storing(composer)
        await pick([("image.png", .image), ("image.png", .image)], composer)
        composer.removeFile(composer.state.files[0].id)
        await pick([("image.heic", .image)], composer)
        #expect(composer.state.files.map(\.name) == ["image-2.jpg", "image.jpg"])
        composer.stop()
    }

    @Test func aRetryKeepsTheName() async {
        let composer = await composer()
        storing(composer)
        await pick([("image.png", .image)], composer)
        server.routes["/agent/media"] = { _ in throw FakeTurnServer.Lost() }
        composer.add([ChatFile(name: "image.png", kind: .image, data: Self.jpeg)])
        await chatEventually("failed") { composer.state.files[1].canRetry }
        // The first name is free now, and another file with the same name comes.
        composer.removeFile(composer.state.files[0].id)
        storing(composer)
        await pick([("image-2.png", .image)], composer)
        composer.retryUpload(composer.state.files[0].id)
        await chatEventually("stored") { composer.state.files[0].status == .ready }
        #expect(composer.state.files.map(\.name) == ["image-2.jpg", "image-2-2.jpg"])
        #expect(uploadedNames == ["image.jpg", "image-2.jpg", "image-2-2.jpg", "image-2.jpg"])
        composer.stop()
    }

    /// The app does not write a GIF again. Its bytes say what it is, and not its name.
    @Test func theBytesSayTheEnding() async {
        let composer = await composer()
        storing(composer)
        composer.add([
            ChatFile(name: "a.gif", kind: .image, data: Self.jpeg),
            ChatFile(name: "a.jpg", kind: .image, data: Data("GIF89a".utf8)),
            ChatFile(name: "b.gif", kind: .image, data: Data("GIF89a".utf8)),
        ])
        await chatEventually("stored") { composer.state.files.allSatisfy { $0.status == .ready } }
        #expect(composer.state.files.map(\.name) == ["a.jpg", "a-2.gif", "b.gif"])
        #expect(Set(uploadedNames) == ["a.jpg", "a-2.gif", "b.gif"])
        composer.stop()
    }

    // MARK: Send again after a failure

    @Test func aFailedMessageTakesItsOwnPlaceAgain() async {
        server.rows = FakeChatBackend.turns(1)
        server.rows += [
            FakeChatBackend.message(
                3, "user", "Say \"hi\"\n\n<attached_file name=\"a.md\" id=\"k\">\npath: attachments/m-1/a.md\n</attached_file>",
                [
                    "model_parts": .array([.array([.integer(0), .integer(3)])]),
                    "media": .array([
                        .object([
                            "id": .string("m-1"), "name": .string("a.md"), "kind": .string("document"),
                            "card": .string("k"),
                        ])
                    ]),
                ])
        ]
        let composer = await composer()
        composer.setText("My draft")
        #expect(texts(composer).count == 3)
        await composer.sendLastAgain()
        let sent = server.sends[0]
        #expect(sent["regenerate"] == .bool(true))
        #expect(sent["user_message"] == server.rows[2].object?["content"])
        #expect(sent["model_parts"] == .array([.array([.integer(0), .integer(3)])]))
        #expect(sent["media_ids"] == .array([.string("m-1")]))
        #expect(sent["media_cards"] == .object(["m-1": .string("k")]))
        // The old copy is gone, and the draft stays.
        #expect(texts(composer).count == 3)
        #expect(composer.state.text == "My draft")
        #expect(composer.canStop)
        await composer.sendLastAgain()
        #expect(server.sends.count == 1)
        composer.stop()
    }

    @Test func aPageThatHoldsWorkMustStay() async {
        let composer = await composer()
        #expect(!composer.holdsWork)
        composer.setText("Draft")
        #expect(composer.holdsWork)
        composer.setText("  ")
        #expect(!composer.holdsWork)
        await write("Fix the test", composer)
        #expect(composer.holdsWork)
        server.finish()
        await ended(composer)
        #expect(!composer.holdsWork)
        composer.stop()
    }

    @Test func answersAndThePicksOfANewChatAreWork() async {
        let composer = await questioned()
        #expect(!composer.holdsWork)
        composer.answer("MySQL", question: 0)
        #expect(composer.holdsWork)
        composer.answer("", question: 0)
        #expect(!composer.holdsWork)
        composer.pick("SQLite", question: 0)
        #expect(composer.holdsWork)
        composer.stop()

        let picks: [(ChatComposer) -> Void] = [
            { $0.setRepository("acme/app") }, { $0.setEnvironment("env-1") }, { $0.setTrustMode(.auto) },
            { $0.setModel(ChatModelChoice(.object(["value": .string("acme/large"), "available": .bool(true)]))) },
        ]
        for pick in picks {
            let new = await self.composer(isNew: true)
            #expect(!new.holdsWork)
            pick(new)
            #expect(new.holdsWork)
            new.stop()
        }
        // After the first message, the server has the place.
        let new = await self.composer(isNew: true)
        new.setRepository("acme/app")
        await write("Hello", new)
        server.finish()
        await ended(new)
        #expect(!new.holdsWork)
        new.stop()
    }

    // MARK: Compact

    private static let compactPath = FakeTurnServer.root + "/compact"

    private func compacting(_ events: String) -> FakeTurnServer.Route {
        { _ in (200, try! JSONDecoder().decode(ChatJSON.self, from: Data(events.utf8))) }
    }

    @Test func compactLoadsTheChatAgain() async {
        let composer = await composer()
        let gate = ChatGate()
        let answer = compacting(
            #"[{"event":"compaction_start","data":{"reason":"manual"}},{"event":"compaction","data":{"summary":"All of it","kept_turns":1}},{"event":"done","data":{}}]"#
        )
        server.routes[Self.compactPath] = { body in
            await gate.pass()
            return try await answer(body)
        }
        #expect(composer.canCompact)
        composer.setText("Next")
        let run = Task { await composer.compact() }
        await chatEventually("runs") { gate.isReached }
        #expect(composer.action == .none(.compacting))
        let more = [Task { await composer.compact() }, Task { await composer.tap() }]
        await chatSettle()
        #expect(server.bodies(Self.compactPath).count == 1)
        gate.open()
        await run.value
        for tap in more { await tap.value }
        #expect(composer.state.notice == nil)
        #expect(composer.action == .send)
        #expect(server.bodies(Self.compactPath).count == 1)
        #expect(server.sends.isEmpty)
        composer.stop()
    }

    @Test func compactSaysWhyItDidNothing() async {
        let composer = await composer()
        server.routes[Self.compactPath] = compacting(#"[{"event":"error","data":{"code":"nothing_to_compact"}}]"#)
        await composer.compact()
        #expect(composer.state.notice == .nothingToCompact)
        server.routes[Self.compactPath] = compacting(#"[{"event":"compaction_start","data":{"reason":"manual"}}]"#)
        await composer.compact()
        // The connection closed with no result, and it is not sent again.
        #expect(composer.state.notice == .compactFailed(.unreachable))
        #expect(server.bodies(Self.compactPath).count == 2)
        server.routes[Self.compactPath] = { _ in (402, .null) }
        await composer.compact()
        #expect(composer.state.notice == .emptyBalance)
        composer.stop()
    }
}
