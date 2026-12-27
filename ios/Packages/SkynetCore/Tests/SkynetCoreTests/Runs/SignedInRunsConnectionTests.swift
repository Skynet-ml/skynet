import Foundation
import Testing
@testable import SkynetCore
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Answers each opened stream with the next result, and the last one again after that.
private actor RunsFakeStreams: EventStreamConnection {
    private(set) var requests: [URLRequest] = []
    private var results: [Result<[ServerSentEvent], any Error>]

    init(_ results: Result<[ServerSentEvent], any Error>...) { self.results = results }

    func open(_ request: URLRequest) async throws -> EventStream {
        requests.append(request)
        let result = results.count > 1 ? results.removeFirst() : results[0]
        let events = try result.get()
        return EventStream { continuation in
            events.forEach { continuation.yield($0) }
            continuation.finish()
        }
    }

    var tokens: [String?] { requests.map { $0.value(forHTTPHeaderField: "Authorization") } }
}

@Suite struct SignedInRunsConnectionTests {
    private let server = FakeServer()
    private let host = URL(string: "https://api.example.com")!
    private let list = RunsRequest(.get, ["optimizations"], query: [("limit", "25")])
    private let pause = RunsRequest(.post, ["optimizations", "r", "pause"])
    private let updates = RunsRequest(.get, ["optimizations", "r", "stream"])
    private let refused = EventStreamError.status(401)

    private func signIn(
        _ streams: RunsFakeStreams = RunsFakeStreams(.success([]))
    ) async throws -> (PhoneSession, SignedInRunsConnection) {
        let session = PhoneSession(
            transport: server, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
        return (session, try await connection(session, streams))
    }

    private func connection(
        _ session: PhoneSession, _ streams: RunsFakeStreams
    ) async throws -> SignedInRunsConnection {
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        let client = SignedInClient(account: account, session: session, transport: server)
        return SignedInRunsConnection(client: client, streams: streams, baseURL: host)
    }

    // MARK: Calls

    @Test func aCallHasTheTokenAndTheTarget() async throws {
        let (_, connection) = try await signIn()
        #expect(try await connection.send(list).status == 404)
        let sent = await server.requests.last
        #expect(sent?.path == "/optimizations?limit=25")
        #expect(sent?.method == "GET")
        #expect(sent?.headers["Authorization"] == "Bearer access-1")
    }

    @Test func aRefusedTokenIsRenewedOnce() async throws {
        let (_, connection) = try await signIn()
        await server.fail(list.target, .answer(401, #"{"code":"desktop.token_expired"}"#))
        #expect(try await connection.send(list).status == 404)
        #expect(await server.count(list.target) == 2)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func aControlGoesOutOnce() async throws {
        let (_, connection) = try await signIn()
        await server.fail(pause.target, .answer(409, #"{"code":"optimization.pause_not_pausable"}"#))
        let answer = try await connection.send(pause)
        #expect(answer.status == 409)
        #expect(
            RunControlProblem(RunFailure(status: answer.status, body: answer.body)) == .notPausableYet)
        #expect(await server.count(pause.target) == 1)

        await server.fail(pause.target, .answerIsLost)
        await #expect(throws: RunFailure.unreachable) { try await connection.send(pause) }
        #expect(await server.count(pause.target) == 2)
    }

    // MARK: Streams

    @Test func aStreamHasTheTokenAndGivesItsEvents() async throws {
        let streams = RunsFakeStreams(
            .success([ServerSentEvent(name: "logs", data: "{}", lastEventID: "7"), ServerSentEvent(data: "é")]))
        let (_, connection) = try await signIn(streams)
        var events: [RunsServerEvent] = []
        for try await event in try await connection.events(updates) { events.append(event) }
        #expect(events.map(\.name) == ["logs", "message"])
        #expect(events.map(\.id) == ["7", nil])
        #expect(events.map { String(decoding: $0.data, as: UTF8.self) } == ["{}", "é"])
        let request = try #require(await streams.requests.first)
        #expect(request.url?.absoluteString == "https://api.example.com/optimizations/r/stream")
        #expect(request.httpMethod == "GET")
        #expect(await streams.tokens == ["Bearer access-1"])
    }

    @Test(arguments: [nil, "desktop.token_expired", "x"])
    func aRefusedStreamOpensAgainWithANewToken(code: String?) async throws {
        let streams = RunsFakeStreams(.failure(EventStreamError.status(401, code: code)), .success([]))
        let (_, connection) = try await signIn(streams)
        for try await _ in try await connection.events(updates) {}
        #expect(await streams.tokens == ["Bearer access-1", "Bearer access-2"])
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func aStreamThatStaysRefusedDoesNotLoop() async throws {
        let streams = RunsFakeStreams(.failure(refused))
        let (_, connection) = try await signIn(streams)
        await #expect(throws: RunFailure.refused(status: 401, code: nil)) { try await connection.events(updates) }
        #expect(await streams.requests.count == 2)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func anotherRefusalOfAStreamNeedsNoNewToken() async throws {
        let streams = RunsFakeStreams(.failure(EventStreamError.status(403)))
        let (_, connection) = try await signIn(streams)
        await #expect(throws: RunFailure.refused(status: 403, code: nil)) { try await connection.events(updates) }
        #expect(await server.count("/desktop/link/token") == 0)
    }

    // MARK: End of the session

    @Test func aRevokedLinkEndsTheSessionAlsoFromAStream() async throws {
        let (session, connection) = try await signIn(RunsFakeStreams(.failure(refused)))
        await server.revokeLink()
        await #expect(throws: RunFailure.refused(status: 401, code: nil)) { try await connection.events(updates) }
        #expect(try await session.start() == .signedOut(.revoked))
    }

    /// The code says that the link is gone, so no refresh asks for it.
    @Test func theCodeOfARevokedLinkEndsTheSessionAtOnce() async throws {
        let streams = RunsFakeStreams(.failure(EventStreamError.status(401, code: "desktop.link_revoked")))
        let (session, connection) = try await signIn(streams)
        await #expect(throws: RunFailure.refused(status: 401, code: nil)) { try await connection.events(updates) }
        #expect(await streams.requests.count == 1)
        #expect(await server.count("/desktop/link/token") == 0)
        #expect(try await session.start() == .signedOut(.revoked))
    }

    @Test func theConnectionOfAnEarlierAccountSendsNothing() async throws {
        let streams = RunsFakeStreams(.success([]))
        let (session, old) = try await signIn(streams)
        try await session.signOut()
        let new = try await connection(session, streams)
        await #expect(throws: RunFailure.refused(status: 401, code: nil)) { try await old.send(list) }
        await #expect(throws: RunFailure.refused(status: 401, code: nil)) { try await old.events(updates) }
        #expect(await server.count(list.target) == 0)
        #expect(await streams.requests.isEmpty)
        _ = try await new.send(list)
        #expect(await server.count(list.target) == 1)
    }

    private static let failures: [(any Error & Sendable, RunFailure)] = [
        (URLError(.notConnectedToInternet), .unreachable),
        (SessionError.server(status: 503, code: "x"), .refused(status: 503, code: "x")),
        (EventStreamError.status(409, code: "x"), .refused(status: 409, code: "x")),
        (EventStreamError.contentType("text/html"), .unreadable),
        (ServerSentEventParser.EventTooLarge(), .unreadable),
        (StoreLocked(), .unreadable),
        (RunFailure.unreachable, .unreachable),
    ]

    @Test func onlyAMissingAnswerReadsAsOffline() {
        for (error, expected) in Self.failures {
            #expect(SignedInRunsConnection.failure(error) as? RunFailure == expected)
        }
        #expect(SignedInRunsConnection.failure(CancellationError()) is CancellationError)
    }
}
