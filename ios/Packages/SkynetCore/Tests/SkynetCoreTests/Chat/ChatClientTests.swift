import Foundation
import Testing

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

@Suite struct ChatClientTests {
    private func client(_ server: FakeChatServer) -> ChatClient {
        ChatClient(
            host: URL(string: "https://api.example.com")!, streams: server, sender: server,
            pause: { _ in })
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
            case .gone:
                // The app loads the stored chat here.
                chat.loseConnection()
            case .reconnecting, .alreadySent:
                break
            }
        }
        return (chat, seen)
    }

    @Test(arguments: ChatFixture.all.filter(\.hasIDs), [0, 2])
    func aDropAtEachEventThenARejoinGivesTheSameTranscript(_ fixture: ChatFixture, repeats: Int) async throws {
        let count = fixture.log.withTurnEnd.count
        for cut in 0...count {
            for fails in [true, false] {
                let server = FakeChatServer(fixture.log, cuts: [cut], cutsFail: fails, repeats: repeats)
                let result = try await play(fixture, client(server).follow(turnID: "t-1"))
                #expect(result.chat.neutral == fixture.transcript, "cut after \(cut) events")
                let frames = result.updates.compactMap { if case let .frame(frame) = $0 { frame.id } else { nil } }
                #expect(frames == Array(1...count), "cut after \(cut) events")
            }
        }
    }

    @Test func aSendGoesOnWithTheTurnThatItStarted() async throws {
        let fixture = ChatFixture.named("rejoin")
        let server = FakeChatServer(fixture.log, cuts: [0, 3, 2])
        let turn = ChatTurnRequest(
            message: fixture.userMessage, conversationID: nil, clientTurnID: "c1c1c1c1-c1c1c1c1", steerKey: "k1")
        let result = try await play(fixture, client(server).send(turn))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.chat.turnID == "t-rejoin")

        let requests = await server.requests
        #expect(requests.map(\.httpMethod) == ["POST", "POST", "GET", "GET"])
        // The repeated send has the same id, so the server starts one turn.
        #expect(requests[0] == requests[1])
        #expect(
            requests.last?.url?.absoluteString
                == "https://api.example.com/optimizations/generalist-agent/turns/t-rejoin/events")
        #expect(requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") } == [nil, nil, "3", "5"])
        let body = try JSONDecoder().decode(ChatJSON.self, from: try #require(requests[0].httpBody))
        #expect(
            body
                == .object([
                    "user_message": .string("Count to four"), "client_turn_id": .string("c1c1c1c1-c1c1c1c1"),
                    "steer_key": .string("k1"), "trust_mode": .string("supervised"), "detach": .bool(true),
                    "history": .string("stored"),
                ]))
    }

    /// An id can name its log, so that a client sees a new one.
    @Test func aNewLogStartsTheTurnAgainFromItsFirstEvent() async throws {
        let fixture = ChatFixture.named("tools")
        func log(_ name: String) -> [ServerSentEvent] {
            fixture.log.map { .init(name: $0.name, data: $0.data, lastEventID: "\(name):\($0.lastEventID)") }
        }
        let server = FakeChatServer(log("a"), cuts: [9])
        await server.replaceLogs([log("b")])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.filter { $0 == .restarted }.count == 1)
        let lastIDs = await server.requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") }
        #expect(lastIDs == [nil, "a:9", nil])
    }

    /// The connection that shows a new log can stay open for as long as the turn runs.
    @Test(.timeLimit(.minutes(1))) func onlyOneConnectionIsOpenOverMoreThanOneNewLog() async throws {
        let fixture = ChatFixture.named("tools")
        func log(_ name: String) -> [ServerSentEvent] {
            fixture.log.map { .init(name: $0.name, data: $0.data, lastEventID: "\(name):\($0.lastEventID)") }
        }
        let all = fixture.log.count
        // Connections 1 and 3 show a new log and stay open. The others break, or end with the turn.
        let server = FakeChatServer(log("a"), cuts: [9, all, 5, all], staysOpen: [1, 3])
        await server.replaceLogs([log("b"), log("b"), log("c"), log("c")])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.filter { $0 == .restarted }.count == 2)
        #expect(await server.requests.count == 5)
        #expect(server.connections.most == 1)
        #expect(server.connections.now == 0)
    }

    /// One connection can change its log more than once before the client gets a whole one.
    @Test(.timeLimit(.minutes(1))) func aLogThatChangesInsideAConnectionClosesIt() async throws {
        let fixture = ChatFixture.named("tools")
        func log(_ name: String) -> [ServerSentEvent] {
            fixture.log.map { .init(name: $0.name, data: $0.data, lastEventID: "\(name):\($0.lastEventID)") }
        }
        let server = FakeChatServer(log("a").prefix(3) + log("b"), staysOpen: [0, 1, 2])
        await server.replaceLogs([log("b").prefix(3) + log("c"), log("c").prefix(3) + log("d"), log("d")])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(server.connections.most == 1)
        #expect(server.connections.now == 0)
    }

    @Test(arguments: [[], [2], [2, 0, 3]]) func aDropLeavesNoConnectionOpen(_ cuts: [Int]) async throws {
        let fixture = ChatFixture.named("tools")
        let server = FakeChatServer(fixture.log, cuts: cuts)
        _ = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(server.connections.most == 1)
        #expect(server.connections.now == 0)
    }

    @Test func aGoneTurnLeavesNoConnectionOpen() async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log, cuts: [4])
        await server.refuse([nil, .status(410)])
        _ = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(server.connections.most == 1)
        #expect(server.connections.now == 0)
    }

    /// A caller leaves after its stop, or its screen goes away: both end the loop over a live connection.
    @Test(.timeLimit(.minutes(1)), arguments: [true, false])
    func aCallerThatLeavesClosesTheConnection(cancels: Bool) async throws {
        let server = FakeChatServer(ChatFixture.named("cut").log, staysOpen: [0])
        let client = client(server)
        let caller = Task {
            var count = 0
            for try await _ in client.follow(turnID: "t-1") {
                count += 1
                if !cancels, count == 2 { break }
            }
        }
        if cancels {
            while server.connections.now == 0 { try await Task.sleep(for: .milliseconds(1)) }
            caller.cancel()
        }
        _ = await caller.result
        for _ in 0..<1000 where server.connections.now > 0 { try await Task.sleep(for: .milliseconds(1)) }
        #expect(server.connections.now == 0)
        #expect(server.connections.most == 1)
        #expect(await server.requests.count == 1)
    }

    /// The parser gives an event without an id the id before it. That is no repeat.
    @Test func aLateEventWithoutAnIdStillCounts() async throws {
        let fixture = ChatFixture.named("text")
        let log = fixture.log.map { event in
            var event = event
            if ["turn_stats", "turn_billed", "conversation_title"].contains(event.name) { event.lastEventID = "" }
            return event
        }
        let result = try await play(fixture, client(FakeChatServer(log)).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
    }

    @Test(arguments: [nil, "x"]) func aLogThatIsGoneEndsTheFollow(code: String?) async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log, cuts: [4])
        await server.refuse([nil, .status(410, code: code)])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.updates.last == .gone)
        #expect(result.updates.count == 6)
    }

    /// The title and the final cost come after `done`, and a server that stops closes the stream before them.
    @Test func aStreamThatClosesAfterDoneIsJoinedAgainWithoutAWord() async throws {
        let fixture = ChatFixture.named("text")
        let done = try #require(fixture.log.firstIndex { $0.name == "done" }) + 1
        let server = FakeChatServer(fixture.log, cuts: [done], cutsFail: false)
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.allSatisfy { if case .frame = $0 { true } else { false } })
        #expect(await server.requests.map { $0.value(forHTTPHeaderField: "Last-Event-ID") } == [nil, "\(done)"])
    }

    /// Another device stopped the turn, or the server did. Its saved part is in the stored chat now.
    @Test func aTurnThatEndsWithoutAReplyEventLoadsTheStoredChatOnce() async throws {
        let fixture = ChatFixture.named("detached_stop")
        let server = FakeChatServer(fixture.log)
        let result = try await play(fixture, client(server).follow(turnID: "101"))
        #expect(
            result.updates.suffix(2).map {
                if case let .frame(frame) = $0 { frame.event == .turnEnd } else { $0 == .gone }
            } == [true, true])
        #expect(await server.requests.count == 1)
    }

    /// The server takes only the whole id of an event.
    @Test func aRejoinSendsTheWholeID() async throws {
        let fixture = ChatFixture.named("detached")
        let server = FakeChatServer(fixture.log, cuts: [6])
        let turn = ChatTurnRequest(message: fixture.userMessage, conversationID: nil)
        let result = try await play(fixture, client(server).send(turn))
        #expect(result.chat.neutral == fixture.transcript)
        let requests = await server.requests
        #expect(requests.last?.url?.path == "/optimizations/generalist-agent/turns/101/events")
        #expect(requests.last?.value(forHTTPHeaderField: "Last-Event-ID") == "5f0c5f0c5f0c5f0c:6")
    }

    @Test(arguments: [nil, "x"]) func aShortServerErrorDoesNotEndTheFollow(code: String?) async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log, cuts: [4])
        await server.refuse([nil, .status(503, code: code), .status(502, code: code)])
        let result = try await play(fixture, client(server).follow(turnID: "t-1"))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(result.updates.contains(.reconnecting(attempt: 3)))
    }

    /// An older server sends no ids. A second send would then start and charge a second turn.
    @Test func aStreamWithoutIdsIsNeverSentAgain() async throws {
        let log = ChatFixture.named("text").log.prefix(4).map { event in
            var event = event
            event.lastEventID = ""
            return event
        }
        let server = FakeChatServer(log, cuts: [4])
        let turn = ChatTurnRequest(message: "Hi", conversationID: nil)
        let result = try await play(ChatFixture.named("text"), client(server).send(turn))
        #expect(result.updates.last == .lost)
        #expect(result.chat.state == .lost)
        #expect(await server.requests.count == 1)
    }

    /// The first send arrived, but its answer did not. The next one learns which turn it started.
    @Test(arguments: ["finished", "running"]) func aRepeatedSendNamesItsFirstTurn(state: String) async throws {
        let server = FakeChatServer([])
        let answer = Data(#"{"conversation_id":"c-1","turn_id":"101","state":"\#(state)"}"#.utf8)
        await server.refuse([.status(503), .contentType("application/json", body: answer)])
        let turn = ChatTurnRequest(message: "Hi", conversationID: "c-1")
        let result = try await play(ChatFixture.named("text"), client(server).send(turn))
        let first = ChatSentTurn(conversationID: "c-1", turnID: "101", isFinished: state == "finished")
        #expect(result.updates == [.reconnecting(attempt: 1), .alreadySent(first)])
        // Each one is the same request, so the server starts one turn.
        let requests = await server.requests
        #expect(requests.count == 2)
        #expect(requests.allSatisfy { $0 == requests[0] })
    }

    /// The person opens a chat whose turn runs. What came before shows, but asks for nothing again.
    @Test func aJoinTellsWhichEventsAreOld() async throws {
        let fixture = ChatFixture.named("joined")
        for cuts in [[], [1], [4]] {
            let server = FakeChatServer(fixture.log, cuts: cuts)
            let result = try await play(fixture, client(server).follow(turnID: "101"))
            #expect(result.chat.neutral == fixture.transcript)
            let frames = result.updates.compactMap { if case let .frame(frame) = $0 { frame } else { nil } }
            #expect(frames.map(\.id) == Array(1...8), "\(cuts)")
            #expect(frames.filter(\.isReplay).map(\.id) == Array(1...5), "\(cuts)")
        }
    }

    /// The app left in the middle of the old events and follows on after its last one.
    @Test func theOldEventsStayOldAfterAPause() async throws {
        let fixture = ChatFixture.named("joined")
        let server = FakeChatServer(fixture.log, cuts: [4])
        var last: ChatFrame?
        for try await update in client(server).follow(turnID: "101") {
            guard case let .frame(frame) = update else { break }
            last = frame
        }
        let left = try #require(last)
        #expect(left.id == 3)
        var numbers: [Int?: Bool] = [:]
        for try await update in client(FakeChatServer(fixture.log))
            .follow(turnID: "101", after: left.place, replayUntil: left.replayUntil)
        {
            if case let .frame(frame) = update { numbers[frame.id] = frame.isReplay }
        }
        #expect(numbers == [4: true, 5: true, 6: false, 7: false, 8: false])
    }

    /// The answer to a repeated send can be the first turn's stream. Nobody saw its events here, so they are new.
    @Test func theStreamOfARepeatedSendIsNotOld() async throws {
        let fixture = ChatFixture.named("joined")
        // The connection breaks before the first event with an id, so only the same send can find the turn.
        let server = FakeChatServer(fixture.log, cuts: [0, 1])
        let turn = ChatTurnRequest(message: fixture.userMessage, conversationID: nil)
        let result = try await play(fixture, client(server).send(turn))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(await server.requests.map(\.httpMethod) == ["POST", "POST", "POST"])
        #expect(result.updates.allSatisfy { if case let .frame(frame) = $0 { !frame.isReplay } else { true } })
    }

    @Test func theIDsOfATurnHaveTheFormOfTheServer() {
        let turn = ChatTurnRequest(message: "Hi", conversationID: nil)
        #expect(turn.clientTurnID.wholeMatch(of: /[A-Za-z0-9_-]{16,64}/) != nil)
        #expect(turn.steerKey.count <= 64)
        #expect(ChatClient.steerKey(ofTurn: "101") == "turn:101")
    }

    @Test func aRefusedSendThrowsItsStatus() async throws {
        let server = FakeChatServer([])
        await server.refuse([.status(402)])
        await #expect(throws: ChatFailure.refused(status: 402, code: nil)) {
            for try await _ in self.client(server).send(ChatTurnRequest(message: "Hi", conversationID: nil)) {}
        }
    }

    /// The server names an error only when it refused the send, so no turn runs. A gateway gives a bare status.
    @Test(arguments: [409, 502, 503]) func aRefusalWithACodeIsNotRepeated(status: Int) async throws {
        let server = FakeChatServer([])
        await server.refuse([.status(status, code: "billing.byok_x")])
        await #expect(throws: ChatFailure.refused(status: status, code: "billing.byok_x")) {
            for try await _ in self.client(server).send(ChatTurnRequest(message: "Hi", conversationID: nil)) {}
        }
        #expect(await server.requests.count == 1)
    }

    /// The first try can have started the turn. The server checks the sign-in before it looks for that turn, so the
    /// code of a later try says nothing about it.
    @Test func aCodeAfterALostTryIsNoRefusal() async throws {
        let fixture = ChatFixture.named("text")
        let server = FakeChatServer(fixture.log)
        await server.refuse([.status(504), .status(503, code: "accounts.monthly_capacity_reached"), nil])
        let turn = ChatTurnRequest(message: fixture.userMessage, conversationID: nil)
        let result = try await play(fixture, client(server).send(turn))
        #expect(result.chat.neutral == fixture.transcript)
        #expect(await server.requests.count == 3)
    }

    @Test func stopSteerAndApproveSendWhatTheServerReads() async throws {
        let server = FakeChatServer([])
        await server.answer("/optimizations/generalist-agent/stop", 204)
        await server.answer("/optimizations/agent-steer", 200, #"{"id":"st-1"}"#)
        await server.answer(
            "/optimizations/generalist-agent/confirm", 200, #"{"resolved":true}"#
        )
        let client = client(server)
        try await client.stop(steerKey: "k1")
        #expect(try await client.steer("Also the docs", steerKey: "k1") == "st-1")
        #expect(try await client.approve("e1", approved: true, forChat: true))
        #expect(try await client.approve("e2", approved: false, note: "Keep it"))

        let bodies = try await server.requests.map {
            try JSONDecoder().decode(ChatJSON.self, from: $0.httpBody ?? Data())
        }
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
            "/optimizations/generalist-agent/stop", 404, #"{"code":"no.turn"}"#)
        await #expect(throws: ChatFailure.refused(status: 404, code: "no.turn")) {
            try await self.client(server).stop(steerKey: "k1")
        }
        await #expect(throws: ChatFailure.unreachable) {
            try await self.client(server).approve("e1", approved: true)
        }
    }
}
