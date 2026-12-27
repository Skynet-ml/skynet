import Foundation
import Testing

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Answers each opened stream with the next result, and the last one again after that.
private actor ChatFakeStreams: EventStreamConnection {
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

@Suite struct SignedInChatConnectionTests {
    private let server = FakeServer()
    private let host = URL(string: "https://api.example.com")!
    private let list = "/agent/conversations?q=a%2Bb&previews=false&limit=25&offset=0"
    private let turn = ChatTurnRequest(message: "Hi", conversationID: "c1", clientTurnID: "t1", steerKey: "k1")
    private let refused = EventStreamError.status(401)

    private func signIn(
        _ streams: ChatFakeStreams = ChatFakeStreams(.success([]))
    ) async throws -> (PhoneSession, SignedInChatConnection) {
        let session = PhoneSession(
            transport: server, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
        return (session, try await connection(session, streams))
    }

    private func connection(
        _ session: PhoneSession, _ streams: ChatFakeStreams
    ) async throws -> SignedInChatConnection {
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        let client = SignedInClient(account: account, session: session, transport: server)
        return SignedInChatConnection(client: client, streams: streams, baseURL: host)
    }

    private func history(_ connection: SignedInChatConnection) -> ChatHistoryClient {
        ChatHistoryClient(host: host, sender: connection)
    }

    private func chat(_ connection: SignedInChatConnection) -> ChatClient {
        ChatClient(host: host, streams: connection, sender: connection, pause: { _ in })
    }

    private func failure(of call: () async throws -> Void) async -> ChatFailure? {
        do { try await call() } catch { return error as? ChatFailure }
        return nil
    }

    // MARK: Calls

    @Test func aCallHasTheTokenAndTheTarget() async throws {
        let (_, connection) = try await signIn()
        await server.fail(list, .answer(200, #"[{"id":"c1"}]"#))
        #expect(try await history(connection).chats(search: "a+b", limit: 25, offset: 0).map(\.?.id) == ["c1"])
        let sent = await server.requests.last
        #expect(sent?.path == list)
        #expect(sent?.method == "GET")
        #expect(sent?.headers["Authorization"] == "Bearer access-1")
    }

    @Test func aRefusedTokenIsRenewedOnce() async throws {
        let (_, connection) = try await signIn()
        await server.fail(list, .answer(401, #"{"code":"desktop.token_expired"}"#))
        let failure = await failure { _ = try await history(connection).chats(search: "a+b", limit: 25, offset: 0) }
        #expect(failure == .refused(status: 404, code: "not_found"))
        #expect(await server.count(list) == 2)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func aChangeWithALostAnswerGoesOutOnce() async throws {
        let (_, connection) = try await signIn()
        await server.fail("/agent/conversations/c1", .answerIsLost)
        let failure = await failure { _ = try await history(connection).rename("c1", to: "Two") }
        #expect(failure == .unreachable)
        #expect(await server.count("/agent/conversations/c1") == 1)
        let sent = await server.requests.last
        #expect(sent?.method == "PATCH")
        #expect(sent?.body.map { String(decoding: $0, as: UTF8.self) } == #"{"title":"Two"}"#)
        #expect(sent?.headers["Content-Type"] == "application/json")
    }

    // MARK: Streams

    @Test func aStreamHasTheTokenAndTheLastPlace() async throws {
        let streams = ChatFakeStreams(
            .success([
                ServerSentEvent(name: "done", data: #"{"assistant_message":"Hi"}"#, lastEventID: "8"),
                ServerSentEvent(name: "turn_end", data: "{}", lastEventID: "9"),
            ]))
        let (_, connection) = try await signIn(streams)
        var count = 0
        for try await update in chat(connection).follow(turnID: "t-1", after: "7") {
            if case .frame = update { count += 1 }
        }
        #expect(count == 2)
        let request = try #require(await streams.requests.first)
        #expect(
            request.url?.absoluteString
                == "https://api.example.com/optimizations/generalist-agent/turns/t-1/events")
        #expect(request.httpMethod == "GET")
        #expect(request.value(forHTTPHeaderField: "Last-Event-ID") == "7")
        #expect(await streams.tokens == ["Bearer access-1"])
    }

    @Test(arguments: [nil, "desktop.token_expired", "x"])
    func aRefusedStreamOpensAgainWithANewToken(code: String?) async throws {
        let done = ServerSentEvent(name: "done", data: #"{"assistant_message":"Hi"}"#, lastEventID: "1")
        let streams = ChatFakeStreams(.failure(EventStreamError.status(401, code: code)), .success([done]))
        let (_, connection) = try await signIn(streams)
        for try await _ in chat(connection).send(turn) {}
        #expect(await streams.tokens == ["Bearer access-1", "Bearer access-2"])
        let requests = await streams.requests
        #expect(requests.map(\.httpMethod) == ["POST", "POST"])
        #expect(requests[0].httpBody == requests[1].httpBody)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func aStreamThatStaysRefusedDoesNotLoop() async throws {
        let streams = ChatFakeStreams(.failure(refused))
        let (_, connection) = try await signIn(streams)
        let failure = await failure { for try await _ in chat(connection).follow(turnID: "t-1") {} }
        #expect(failure == .refused(status: 401, code: nil))
        #expect(await streams.requests.count == 2)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func anotherRefusalOfAStreamNeedsNoNewToken() async throws {
        let streams = ChatFakeStreams(.failure(EventStreamError.status(403)))
        let (_, connection) = try await signIn(streams)
        let failure = await failure { for try await _ in chat(connection).follow(turnID: "t-1") {} }
        #expect(failure == .refused(status: 403, code: nil))
        #expect(await server.count("/desktop/link/token") == 0)
    }

    // MARK: End of the session

    @Test func aRevokedLinkEndsTheSessionAlsoFromAStream() async throws {
        let (session, connection) = try await signIn(ChatFakeStreams(.failure(refused)))
        await server.revokeLink()
        let failure = await failure { for try await _ in chat(connection).follow(turnID: "t-1") {} }
        #expect(failure == .refused(status: 401, code: nil))
        #expect(try await session.start() == .signedOut(.revoked))
    }

    /// The code says that the link is gone, so no refresh asks for it.
    @Test func theCodeOfARevokedLinkEndsTheSessionAtOnce() async throws {
        let streams = ChatFakeStreams(.failure(EventStreamError.status(401, code: "desktop.link_revoked")))
        let (session, connection) = try await signIn(streams)
        let failure = await failure { for try await _ in chat(connection).follow(turnID: "t-1") {} }
        #expect(failure == .refused(status: 401, code: nil))
        #expect(await streams.requests.count == 1)
        #expect(await server.count("/desktop/link/token") == 0)
        #expect(try await session.start() == .signedOut(.revoked))
    }

    @Test func theConnectionOfAnEarlierAccountSendsNothing() async throws {
        let streams = ChatFakeStreams(.success([]))
        let (session, old) = try await signIn(streams)
        try await session.signOut()
        let new = try await connection(session, streams)
        let sent = await server.requests.count
        let calls: [() async throws -> Void] = [
            { _ = try await history(old).page("c1", limit: 1, before: nil) },
            { for try await _ in chat(old).follow(turnID: "t-1") {} },
            { for try await _ in chat(old).send(turn) {} },
        ]
        for call in calls { #expect(await failure(of: call) == .refused(status: 401, code: nil)) }
        #expect(await server.requests.count == sent)
        #expect(await streams.requests.isEmpty)
        _ = await failure { _ = try await history(new).page("c1", limit: 1, before: nil) }
        #expect(await server.requests.count == sent + 1)
    }

    private static let failures: [(any Error & Sendable, ChatFailure)] = [
        (URLError(.notConnectedToInternet), .unreachable),
        (SessionError.server(status: 503, code: "x"), .refused(status: 503, code: "x")),
        (ServerSentEventParser.EventTooLarge(), .unreadable),
        (StoreLocked(), .unreadable),
        (ChatFailure.unreachable, .unreachable),
    ]

    @Test func onlyAMissingAnswerReadsAsOffline() {
        for (error, expected) in Self.failures {
            #expect(SignedInChatConnection.failure(error) as? ChatFailure == expected)
        }
        #expect(SignedInChatConnection.failure(CancellationError()) is CancellationError)
    }
}
