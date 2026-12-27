import Foundation
import Testing

@testable import SkynetCore

@Suite struct ChatClientTests {
    private func client(_ server: FakeChatServer) -> ChatClient {
        ChatClient(connection: server, pause: { _ in })
    }

    /// Follow a turn as the chat screen does.
    private func play(
        _ fixture: ChatFixture, _ updates: AsyncThrowingStream<ChatUpdate, any Error>
    ) async throws -> (chat: ChatTranscript, updates: [ChatUpdate]) {
        var chat = ChatTranscript()
        chat.startTurn(fixture.userMessage)
        var seen: [ChatUpdate] = []
        var events = 0
        for try await update in updates {
            seen.append(update)
            switch update {
            case let .frame(frame):
                chat.apply(frame.event)
                events += 1
                if events == fixture.stopAfter { chat.stop() }
            case .restarted:
                // The stored chat holds the user's message, and the turn has no reply yet.
                chat = ChatTranscript()
                chat.startTurn(fixture.userMessage)
            case .lost:
                chat.loseConnection()
            case .gone, .reconnecting:
                break
            }
        }
        return (chat, seen)
    }

    @Test(arguments: ChatFixture.all, [0, 2])
    func aDropAtEachEventThenARejoinGivesTheSameTranscript(_ fixture: ChatFixture, repeats: Int) async throws {
        for cut in 0...fixture.log.count {
            let server = FakeChatServer(fixture.log, cuts: [cut], repeats: repeats)
            let result = try await play(fixture, client(server).follow(turnID: "t-1"))
            #expect(result.chat.neutral == fixture.transcript, "cut after \(cut) events")
            let frames = result.updates.compactMap { if case let .frame(frame) = $0 { frame.id } else { nil } }
            #expect(frames == Array(1...fixture.log.count), "cut after \(cut) events")
        }
    }

    @Test func aSendGoesOnWithTheTurnThatItStarted() async throws {
        let fixture = ChatFixture.named("rejoin")
        let server = FakeChatServer(fixture.log, cuts: [0, 3, 2])
        let turn = ChatTurnRequest(
            message: fixture.userMessage, conversationID: nil, clientTurnID: "c1", steerKey: "k1")
        let result = try await play(fixture, client(server).send(turn))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.chat.turnID == "t-rejoin")

        let requests = await server.requests
        #expect(requests.map(\.method) == ["POST", "POST", "GET", "GET"])
        // The repeated send has the same id, so the server starts one turn.
        #expect(requests[0] == requests[1])
        #expect(requests.map(\.path).last == "/optimizations/generalist-agent/turns/t-rejoin/events")
        #expect(requests.map { $0.headers["Last-Event-ID"] } == [nil, nil, "3", "5"])
        let body = try JSONDecoder().decode(ChatJSON.self, from: try #require(requests[0].body))
        #expect(
            body
                == .object([
                    "user_message": .string("Count to four"), "client_turn_id": .string("c1"),
                    "steer_key": .string("k1"), "trust_mode": .string("supervised"), "detach": .bool(true),
                    "history": .string("stored"),
                ]))
    }

    @Test func aNewLogStartsTheTurnAgainFromItsFirstEvent() async throws {
        let fixture = ChatFixture.named("tools")
        let server = FakeChatServer(fixture.log, cuts: [9])
        await server.beforeRejoin { $0.restart(fixture.log, logID: "log-2") }
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.filter { $0 == .restarted }.count == 1)
        #expect(await server.requests.map { $0.headers["Last-Event-ID"] } == [nil, "9", nil])
    }

    @Test func aLogThatIsGoneEndsTheFollow() async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log, cuts: [4])
        await server.refuse([200, 410])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.updates.last == .gone)
        #expect(result.updates.count == 6)
        #expect(result.chat.state == .streaming)
    }

    @Test func aShortServerErrorDoesNotEndTheFollow() async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log, cuts: [4])
        await server.refuse([200, 503, 502])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.contains(.reconnecting(attempt: 3)))
    }

    /// An older server sends no ids. A second send would then start and charge a second turn.
    @Test func aStreamWithoutIdsIsNeverSentAgain() async throws {
        let log = ChatFixture.named("text").log.prefix(4).map { event in
            var event = event
            event.id = nil
            return event
        }
        let server = FakeChatServer(log, cuts: [4])
        let turn = ChatTurnRequest(message: "Hi", conversationID: nil)
        let result = try await play(ChatFixture.named("text"), client(server).send(turn))
        #expect(result.updates.last == .lost)
        #expect(result.chat.state == .lost)
        #expect(await server.requests.count == 1)
    }

    @Test func aRefusedSendThrowsItsCode() async throws {
        let server = FakeChatServer([])
        await server.refuse([402])
        await #expect(throws: ChatFailure.refused(status: 402, code: "some.code")) {
            for try await _ in self.client(server).send(ChatTurnRequest(message: "Hi", conversationID: nil)) {}
        }
    }

    @Test func stopSteerAndApproveSendWhatTheServerReads() async throws {
        let server = FakeChatServer([])
        await server.answer("/optimizations/generalist-agent/stop", ChatResponse(status: 204))
        await server.answer("/optimizations/agent-steer", ChatResponse(status: 200, body: Data(#"{"id":"st-1"}"#.utf8)))
        await server.answer(
            "/optimizations/generalist-agent/confirm", ChatResponse(status: 200, body: Data(#"{"resolved":true}"#.utf8))
        )
        let client = client(server)
        try await client.stop(steerKey: "k1")
        #expect(try await client.steer("Also the docs", steerKey: "k1") == "st-1")
        #expect(try await client.approve("e1", approved: true, forChat: true))
        #expect(try await client.approve("e2", approved: false, note: "Keep it"))

        let bodies = try await server.requests.map { try JSONDecoder().decode(ChatJSON.self, from: $0.body ?? Data()) }
        #expect(
            bodies == [
                .object(["steer_key": .string("k1")]),
                .object(["steer_key": .string("k1"), "text": .string("Also the docs")]),
                .object(["call_id": .string("e1"), "approved": .bool(true), "scope": .string("conversation")]),
                .object([
                    "call_id": .string("e2"), "approved": .bool(false), "scope": .string("once"),
                    "note": .string("Keep it"),
                ]),
            ])
    }

    @Test func aRefusedAnswerThrows() async throws {
        let server = FakeChatServer([])
        await server.answer(
            "/optimizations/generalist-agent/stop", ChatResponse(status: 404, body: Data(#"{"code":"no.turn"}"#.utf8)))
        await #expect(throws: ChatFailure.refused(status: 404, code: "no.turn")) {
            try await self.client(server).stop(steerKey: "k1")
        }
        await #expect(throws: ChatFailure.unreachable) {
            try await self.client(server).approve("e1", approved: true)
        }
    }
}
