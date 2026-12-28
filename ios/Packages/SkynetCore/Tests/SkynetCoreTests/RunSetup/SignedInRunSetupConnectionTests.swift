import Foundation
import Testing

@testable import SkynetCore

@Suite struct SignedInRunSetupConnectionTests {
    private let server = FakeServer()
    private let start = RunSetupPendingStart(
        key: "key-1", conversationID: "chat-1", writer: "phone-1", revision: 3, limitCents: 300, payments: [],
        secretIDs: [])

    private func signIn() async throws -> (PhoneSession, SignedInRunSetupConnection) {
        let session = PhoneSession(
            transport: server, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
        return (session, try await connection(session))
    }

    private func connection(_ session: PhoneSession) async throws -> SignedInRunSetupConnection {
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        return SignedInRunSetupConnection(
            client: SignedInClient(account: account, session: session, transport: server))
    }

    private func sent(_ target: String) async -> [SessionRequest] {
        await server.requests.filter { $0.path == target }
    }

    @Test func aStartHasItsKeyItsBodyAndMinutesOfTime() async throws {
        let (_, connection) = try await signIn()
        let submit = try RunSetupContract.submit(start)
        #expect(try await connection.send(submit).status == 404)
        let request = try #require(await sent(submit.target).first)
        #expect(request.method == "POST")
        #expect(request.headers == ["Authorization": "Bearer access-1", "Idempotency-Key": "key-1"])
        #expect(request.body == submit.body)
        #expect(request.timeout == 300)
    }

    @Test func anotherCallHasNoKeyAndTheNormalTime() async throws {
        let (_, connection) = try await signIn()
        _ = try await connection.send(RunSetupRequest(.get, ["connectors"]))
        let request = try #require(await sent("/connectors").first)
        #expect(request.headers.keys.sorted() == ["Authorization"])
        #expect(request.body == nil)
        #expect(request.timeout == 30)
    }

    @Test func aLostStartIsNotRepeated() async throws {
        let (_, connection) = try await signIn()
        let submit = try RunSetupContract.submit(start)
        await server.fail(submit.target, .answerIsLost)
        await #expect(throws: RunSetupFailure.unreachable) { try await connection.send(submit) }
        #expect(await sent(submit.target).count == 1)
    }

    @Test func aRefusedTokenIsRenewedOnceWithTheSameKey() async throws {
        let (_, connection) = try await signIn()
        let submit = try RunSetupContract.submit(start)
        await server.fail(submit.target, .answer(401, #"{"code":"desktop.token_expired"}"#))
        _ = try await connection.send(submit)
        let requests = await sent(submit.target)
        #expect(requests.map { $0.headers["Idempotency-Key"] } == ["key-1", "key-1"])
        #expect(requests.map { $0.headers["Authorization"] } == ["Bearer access-1", "Bearer access-2"])
    }

    @Test func theConnectionOfAnEarlierAccountSendsNothing() async throws {
        let (session, old) = try await signIn()
        try await session.signOut()
        let new = try await connection(session)
        let submit = try RunSetupContract.submit(start)
        await #expect(throws: RunSetupFailure.refused(status: 401, code: nil)) { try await old.send(submit) }
        #expect(await sent(submit.target).isEmpty)
        _ = try await new.send(submit)
        #expect(await sent(submit.target).count == 1)
    }

    @Test func eachFailureKeepsItsMeaning() {
        let failures: [(any Error, RunSetupFailure)] = [
            (URLError(.notConnectedToInternet), .unreachable), (CancellationError(), .unreachable),
            (SessionError.server(status: 503, code: "x"), .refused(status: 503, code: "x")),
            (StoreLocked(), .unreadable), (RunSetupFailure.unreadable, .unreadable),
        ]
        for (error, expected) in failures { #expect(SignedInRunSetupConnection.failure(error) == expected) }
    }
}
