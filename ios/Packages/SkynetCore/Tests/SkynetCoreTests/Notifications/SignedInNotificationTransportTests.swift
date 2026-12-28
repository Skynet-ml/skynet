import Foundation
import Testing

@testable import SkynetCore

/// The calls on the fake server of the session tests. Its `answer` faults stand for the notification routes.
@Suite(.timeLimit(.minutes(1))) struct SignedInNotificationTransportTests {
    private let server = FakeServer()
    private let session: PhoneSession
    private let transport: SignedInNotificationTransport
    private let devices = "/notifications/push/devices"

    init() {
        session = PhoneSession(transport: server, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
        transport = SignedInNotificationTransport(session: session, transport: server)
    }

    private func signIn() async throws -> SessionAccount {
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        return account
    }

    @Test func aCallHasTheTokenAndGivesTheBody() async throws {
        let account = try await signIn()
        await server.fail("/notifications/unread-count", .answer(200, #"{"focused": 0, "everything": 4}"#))
        #expect(try await NotificationClient(transport: transport, account: account).unreadCount() == 4)
        await server.fail(devices, .answer(201, "{}"))
        _ = try await transport.send(SessionRequest(method: "PUT", path: devices), as: account)
        #expect(await server.requests.map(\.path) == ["/notifications/unread-count", devices])
    }

    @Test func aRefusalIsAnError() async throws {
        let account = try await signIn()
        await server.fail(devices, .answer(403, "{}"))
        await #expect(throws: NotificationTransportError.status(403)) {
            try await transport.send(SessionRequest(method: "PUT", path: devices), as: account)
        }
    }

    @Test func aCallOfAnEarlierSignInNeverUsesThePresentOne() async throws {
        let first = try await signIn()
        try await session.signOut()
        let second = try await signIn()
        #expect(first.id != second.id)
        let before = await server.requests.count
        await #expect(throws: SessionError.signedOut) {
            try await transport.send(SessionRequest(method: "PUT", path: devices), as: first)
        }
        #expect(await server.requests.count == before)
    }

    /// The refresh is shared, so neither the limit nor a cancel stops it. The call must still end.
    @Test(arguments: [true, false]) func aStuckRefreshDoesNotHoldTheCall(isCancelled: Bool) async throws {
        let account = try await signIn()
        await server.forgetAccessToken()
        await server.beforeAnswer { request in
            if request.path == "/desktop/link/token" { try? await Task.sleep(for: .seconds(20)) }
        }
        let start = ContinuousClock.now
        let limit: TimeInterval = isCancelled ? 30 : 0.2
        let call = Task {
            try await transport.send(
                SessionRequest(method: "GET", path: "/billing/wallet", timeout: limit), as: account)
        }
        await notificationEventually { await server.count("/desktop/link/token") == 1 }
        if isCancelled { call.cancel() }
        let result = await call.result
        #expect(throws: (any Error).self) { try result.get() }
        #expect(ContinuousClock.now - start < .seconds(10))
    }

    @Test func signOutRemovesTheDeviceAndThenRevokes() async throws {
        let account = try await signIn()
        let store = NotificationFakeStore()
        let registrar = DeviceRegistrar(
            transport: transport, system: NotificationFakeSystem(.allowed), store: store,
            environment: .sandbox, appVersion: "1.0", locale: "en")
        await server.fail(devices, .answer(200, "{}"))
        await registrar.signedIn(account)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await server.fail(devices, .answer(200, "{}"))
        let isRevoked = try await registrar.signOut { try await session.signOut() }
        #expect(isRevoked)
        let calls = await server.requests.map { "\($0.method) \($0.path)" }
        #expect(calls == ["PUT \(devices)", "DELETE \(devices)", "POST /desktop/link/revoke"])
        #expect(await server.requests[1].headers["Authorization"] == "Bearer access-1")
        #expect(store.deviceOwner == nil)
    }
}
