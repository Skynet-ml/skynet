import Foundation
import Testing

@testable import SkynetCore

/// The person allows the work of the AI before the first request that starts it or goes on with it.
@MainActor
struct ChatConsentTests {
    /// Stands in for the consent sheet.
    @MainActor
    private final class Person {
        /// The next answers; after them, "Allow".
        var answers: [Bool] = []
        /// One for each question: whether the server refused before it.
        private(set) var asked: [Bool] = []
        var beforeAnswer: @MainActor () async -> Void = {}

        func ask(_ wasRefused: Bool) async -> Bool {
            asked.append(wasRefused)
            await beforeAnswer()
            return answers.isEmpty ? true : answers.removeFirst()
        }
    }

    private static let confirm = FakeTurnServer.root + "/confirm"
    private static let missing = (403, ChatJSON.object(["code": .string("ai_consent.required")]))
    private static let missingNotice = ChatComposer.Notice.refused(
        .refused(status: 403, code: "ai_consent.required"))

    private let server = FakeTurnServer()
    private let person = Person()

    private func composer() async -> ChatComposer {
        let chat = ChatModel(source: server.source("c-1"), pace: FakeChatClock().pace)
        server.rows = FakeChatBackend.turns(1)
        let composer = ChatComposer(
            chat: chat, client: server.client(), locale: { "en" }, timeZone: { "UTC" })
        composer.requireConsent = { [person] in await person.ask($0) }
        composer.start()
        await chatEventually("loaded") { chat.state.phase == .ready }
        return composer
    }

    private func running() async -> ChatComposer {
        let composer = await composer()
        composer.setText("Fix the test")
        await composer.tap()
        #expect(composer.chat.state.isWorking)
        return composer
    }

    private func asking() async -> ChatComposer {
        let composer = await running()
        server.routes[Self.confirm] = { _ in (200, .object(["resolved": .bool(true)])) }
        server.emit("tool_start", #"{"id":"a-1","tool":"exec_command","arguments":{}}"#)
        server.emit(
            "pending_approval",
            #"{"id":"a-1","tool":"exec_command","arguments":{"cmd":"ls"},"chat_rule":true}"#)
        await chatEventually("asks") { composer.state.approvals.count == 1 }
        return composer
    }

    @Test func theFirstSendAsksBeforeItsRequest() async {
        let composer = await composer()
        let server = server
        person.beforeAnswer = { #expect(server.sends.isEmpty) }
        composer.setText("Fix the test")
        await composer.tap()
        #expect(person.asked == [false])
        #expect(server.sends.count == 1)
        #expect(composer.state.text == "")
        composer.stop()
    }

    @Test func notNowKeepsTheDraftAndItsFiles() async {
        let composer = await composer()
        server.routes["/agent/media"] = { _ in
            (201, .object(["id": .string("m-1"), "name": .string("a.jpg"), "kind": .string("image")]))
        }
        composer.setText("Fix the test")
        let photo = Data([0xFF, 0xD8, 0xFF, 0xE0]) + Data(count: 20)
        composer.add([ChatFile(name: "a.jpg", kind: .image, data: photo)])
        await chatEventually("stored") { composer.action == .send }
        person.answers = [false]
        await composer.tap()
        #expect(server.sends.isEmpty)
        #expect(composer.state.text == "Fix the test")
        #expect(composer.state.files.count == 1)
        #expect(composer.state.notice == nil)
        #expect(composer.action == .send)
        await composer.tap()
        #expect(person.asked == [false, false])
        #expect(server.sends.map { $0["media_ids"] } == [.array([.string("m-1")])])
        composer.stop()
    }

    @Test func aDoubleTapWhileThePersonReadsSendsOneMessage() async {
        let composer = await composer()
        let gate = ChatGate()
        person.beforeAnswer = { await gate.pass() }
        composer.setText("Fix the test")
        let taps = [Task { await composer.tap() }, Task { await composer.tap() }]
        await chatEventually("asks") { gate.isReached }
        gate.open()
        for tap in taps { await tap.value }
        #expect(server.sends.count == 1)
        composer.stop()
    }

    /// The server has a newer text than the one that the person allowed.
    @Test func aRefusedSendAsksAgainAndSendsTheSameMessage() async {
        let composer = await composer()
        server.fault = .status(403, code: "ai_consent.required")
        composer.setText("Fix the test")
        await composer.tap()
        #expect(person.asked == [false, true])
        #expect(server.sends.count == 2)
        #expect(server.ids("Fix the test").count == 1)
        #expect(composer.state.text == "")
        #expect(composer.state.notice == nil)
        composer.stop()
    }

    @Test func notNowAfterARefusalKeepsTheDraftWithNoError() async {
        let composer = await composer()
        server.fault = .status(403, code: "ai_consent.required")
        person.answers = [true, false]
        composer.setText("Fix the test")
        await composer.tap()
        #expect(server.sends.count == 1)
        #expect(composer.state.text == "Fix the test")
        #expect(composer.state.notice == nil)
        #expect(!composer.state.isSending)
        composer.stop()
    }

    @Test func aServerThatStaysAtItsRefusalIsNotAskedForEver() async {
        let composer = await composer()
        server.fault = .status(403, code: "ai_consent.required")
        server.faultStays = true
        composer.setText("Fix the test")
        await composer.tap()
        #expect(person.asked == [false, true])
        #expect(server.sends.count == 2)
        #expect(composer.state.text == "Fix the test")
        #expect(composer.state.notice == Self.missingNotice)
        composer.stop()
    }

    @Test func aSteerAsksAndComesBackAfterARefusal() async {
        let composer = await running()
        person.answers = [false]
        composer.setText("Also the docs")
        await composer.tap()
        #expect(server.bodies(FakeTurnServer.steerPath).isEmpty)
        #expect(composer.state.text == "Also the docs")
        server.routes[FakeTurnServer.steerPath] = { _ in Self.missing }
        person.answers = [true, false]
        await composer.tap()
        #expect(person.asked == [false, false, false, true])
        #expect(server.bodies(FakeTurnServer.steerPath).count == 1)
        #expect(composer.state.text == "Also the docs")
        #expect(composer.state.notice == nil)
        #expect(!composer.state.isSending)
        composer.stop()
    }

    @Test func aStopDoesNotAsk() async {
        let composer = await running()
        #expect(composer.action == .stop)
        await composer.tap()
        #expect(person.asked == [false], "only the send asked")
        composer.stop()
    }

    @Test func onlyAYesToTheAgentAsks() async {
        let composer = await asking()
        person.answers = [false]
        await composer.choose(.once, approval: "a-1")
        #expect(person.asked.count == 2)
        #expect(server.bodies(Self.confirm).isEmpty)
        #expect(composer.state.approvals[0].phase == .open)
        await composer.choose(.decline, approval: "a-1")
        #expect(person.asked.count == 2)
        #expect(server.bodies(Self.confirm).count == 1)
        #expect(composer.state.approvals[0].phase == .sent(.decline))
        composer.stop()
    }

    /// The model reads the note.
    @Test func aNoWithANoteAsks() async {
        let composer = await asking()
        person.answers = [false]
        await composer.choose(.decline, approval: "a-1", note: "Use the other file.")
        #expect(person.asked.count == 2)
        #expect(server.bodies(Self.confirm).isEmpty)
        #expect(composer.state.approvals[0].phase == .open)
        await composer.choose(.decline, approval: "a-1", note: "Use the other file.")
        #expect(person.asked.count == 3)
        #expect(server.bodies(Self.confirm).count == 1)
        #expect(composer.state.approvals[0].phase == .sent(.decline))
        composer.stop()
    }

    @Test func aNoWithAnEmptyNoteDoesNotAsk() async {
        let composer = await asking()
        await composer.choose(.decline, approval: "a-1", note: " \n ")
        #expect(person.asked.count == 1)
        #expect(composer.state.approvals[0].phase == .sent(.decline))
        composer.stop()
    }

    @Test func aRefusedYesLeavesTheCardOpen() async {
        let composer = await asking()
        server.routes[Self.confirm] = { _ in Self.missing }
        await composer.choose(.forChat, approval: "a-1")
        #expect(person.asked.count == 1, "the first tap sends nothing")
        person.answers = [true, false]
        await composer.confirmApproval("a-1")
        #expect(person.asked == [false, false, true])
        #expect(composer.state.approvals[0].phase == .confirming(.forChat))
        #expect(composer.state.notice == nil)
        server.routes[Self.confirm] = { _ in (200, .object(["resolved": .bool(true)])) }
        await composer.confirmApproval("a-1")
        #expect(composer.state.approvals[0].phase == .sent(.forChat))
        composer.stop()
    }

    /// Both start a turn of the model, also when the person writes nothing.
    @Test func aRepeatAndNoAnswerToAQuestionAskToo() async {
        let composer = await running()
        server.emit("tool_start", #"{"id":"q-1","tool":"ask_user","arguments":{}}"#)
        let question = ChatJSON.object([
            "title": .string("Database"),
            "questions": .array([
                .object([
                    "question": .string("Which database?"), "header": .string("Store"), "multiSelect": .bool(false),
                    "options": .array(
                        ["SQLite", "Postgres"].map {
                            .object(["label": .string($0), "description": .string("")])
                        }),
                ])
            ])
        ])
        server.emit(
            "tool_end",
            .object([
                "id": .string("q-1"), "tool": .string("ask_user"), "status": .string("ok"), "result": question,
            ]))
        await chatSettle()
        server.finish(
            "Please choose.",
            tools: [
                .object([
                    "id": .string("q-1"), "tool": .string("ask_user"), "status": .string("done"),
                    "payload": .object(["result": question]),
                ])
            ])
        await chatEventually("asks") { composer.state.question != nil }
        person.answers = [false, false]
        await composer.sendLastAgain()
        await composer.declineQuestion()
        #expect(person.asked == [false, false, false])
        #expect(server.sends.count == 1)
        #expect(composer.state.question != nil)
        await composer.declineQuestion()
        #expect(server.sends.count == 2)
        composer.stop()
    }
}
