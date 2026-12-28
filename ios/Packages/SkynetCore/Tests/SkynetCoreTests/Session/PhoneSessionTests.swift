import Foundation
import Testing
@testable import SkynetCore

private let tokenPath = "/desktop/link/token"
private let person = SessionAccount(id: "dl_1", email: "person@example.com", name: "Person")

/// One phone: a new `PhoneSession` with the same store is the app after a kill.
private struct Phone {
    let server = FakeServer()
    let store = FakeTokenStore()
    let install = FakeInstallMarker(isSet: true)
    let clock = FakeClock()

    func launch() -> PhoneSession {
        PhoneSession(transport: server, store: store, install: install, now: { [clock] in clock.now })
    }

    func signIn() async throws -> PhoneSession {
        let session = launch()
        try await session.begin(server.mintTokens())
        return session
    }
}

@Suite struct PhoneSessionTests {
    private let phone = Phone()

    @Test func aFreshTokenNeedsNoRefreshAndASecondStartKeepsTheSession() async throws {
        let session = try await phone.signIn()
        #expect(try await session.accessToken(of: "dl_1") == "access-1")
        let next = phone.launch()
        #expect(try await next.start() == .signedIn(person))
        #expect(try await next.accessToken(of: "dl_1") == "access-1")
        #expect(await phone.server.count(tokenPath) == 0)
    }

    @Test func tenCallsWithAnOldTokenCauseOneRefresh() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        let tokens = try await withThrowingTaskGroup(of: String.self) { group in
            for _ in 0..<10 { group.addTask { try await session.accessToken(of: "dl_1") } }
            return try await group.reduce(into: Set<String>()) { $0.insert($1) }
        }
        #expect(tokens == ["access-2"])
        #expect(await phone.server.count(tokenPath) == 1)
    }

    @Test func tenRefusedCallsCauseOneRefresh() async throws {
        let session = try await phone.signIn()
        let tokens = try await withThrowingTaskGroup(of: String.self) { group in
            for _ in 0..<10 {
                group.addTask {
                    try await session.accessToken(of: "dl_1", replacing: "access-1", code: "desktop.token_expired")
                }
            }
            return try await group.reduce(into: Set<String>()) { $0.insert($1) }
        }
        #expect(tokens == ["access-2"])
        let late = try await session.accessToken(of: "dl_1", replacing: "access-1", code: "desktop.token_expired")
        #expect(late == "access-2")
        #expect(await phone.server.count(tokenPath) == 1)
    }

    @Test func aCancelledCallerDoesNotStopTheRefreshOfTheOthers() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        let first = Task { try await session.accessToken(of: "dl_1") }
        while await phone.server.count(tokenPath) == 0 { await Task.yield() }
        first.cancel()
        #expect(try await session.accessToken(of: "dl_1") == "access-2")
        #expect(await phone.server.count(tokenPath) == 1)
    }

    @Test func theRefreshIDIsSavedBeforeTheRequestAndGoesAwayWithTheNewPair() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        let store = phone.store
        let saved = Saved()
        await phone.server.beforeAnswer { _ in await saved.set(store.session?.pendingRefreshID) }
        _ = try await session.accessToken(of: "dl_1")
        let sent = await phone.server.bodies(tokenPath)[0]["refresh_id"]
        #expect(sent != nil)
        #expect(await saved.value == sent)
        #expect(store.session?.refreshToken == "refresh-2")
        #expect(store.session?.pendingRefreshID == nil)
    }

    @Test func aKillBeforeTheAnswerArrivesKeepsTheSession() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        await phone.server.fail(tokenPath, .answerIsLost)
        await #expect(throws: URLError.self) { try await session.accessToken(of: "dl_1") }

        let next = phone.launch()
        #expect(try await next.accessToken(of: "dl_1") == "access-3")
        let ids = await phone.server.bodies(tokenPath).map { $0["refresh_id"] }
        #expect(ids[0] == ids[1])
        phone.clock.advance(3600)
        #expect(try await next.accessToken(of: "dl_1") == "access-4")
        #expect(await !phone.server.linkIsRevoked)
    }

    @Test func aKillAfterTheAnswerButBeforeTheSaveKeepsTheSession() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        phone.store.allowSaves(1)
        await #expect(throws: StoreLocked.self) { try await session.accessToken(of: "dl_1") }
        phone.store.allowSaves(.max)

        let next = phone.launch()
        #expect(try await next.accessToken(of: "dl_1") == "access-3")
        phone.clock.advance(3600)
        #expect(try await next.accessToken(of: "dl_1") == "access-4")
        #expect(await !phone.server.linkIsRevoked)
    }

    @Test func aKillAfterTheSaveKeepsTheSession() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        _ = try await session.accessToken(of: "dl_1")
        let next = phone.launch()
        #expect(try await next.accessToken(of: "dl_1") == "access-2")
        #expect(await phone.server.count(tokenPath) == 1)
    }

    @Test func anUnsavedPairIsNeverUsed() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        phone.store.allowSaves(1)
        await #expect(throws: StoreLocked.self) { try await session.accessToken(of: "dl_1") }
        await #expect(throws: StoreLocked.self) { try await session.accessToken(of: "dl_1") }
        #expect(phone.store.session?.refreshToken == "refresh-1")
    }

    @Test func noRequestLeavesWhenTheRefreshIDCannotBeSaved() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        phone.store.isLocked = true
        await #expect(throws: StoreLocked.self) { try await session.accessToken(of: "dl_1") }
        #expect(await phone.server.count(tokenPath) == 0)
    }

    @Test(arguments: [
        (503, #"{"code": "service.unavailable"}"#, "service.unavailable"),
        (429, #"{"code": "rate_limit.exceeded", "params": {"retry_after": 9}}"#, "rate_limit.exceeded"),
        (401, "<html>proxy</html>", nil),
    ] as [(Int, String, String?)])
    func aServerFailureKeepsTheSession(status: Int, body: String, code: String?) async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        await phone.server.fail(tokenPath, .answer(status, body))
        await #expect(throws: SessionError.server(status: status, code: code)) {
            try await session.accessToken(of: "dl_1")
        }
        #expect(try await session.accessToken(of: "dl_1") == "access-2")
    }

    @Test func aMalformedAnswerKeepsTheSession() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        await phone.server.fail(tokenPath, .answer(200, "{}"))
        await #expect(throws: DecodingError.self) { try await session.accessToken(of: "dl_1") }
        #expect(try await session.accessToken(of: "dl_1") == "access-2")
    }

    @Test func aRevokedLinkGoesToSignInAtTheRefresh() async throws {
        let session = try await phone.signIn()
        var states = await session.states().makeAsyncIterator()
        #expect(await states.next() == .signedIn(person))
        phone.clock.advance(3600)
        await phone.server.revokeLink()
        await #expect(throws: SessionError.signedOut) { try await session.accessToken(of: "dl_1") }
        #expect(await states.next() == .signedOut(.revoked))
        #expect(phone.store.isEmpty)
    }

    @Test func aRevokedLinkGoesToSignInAtAnyCall() async throws {
        let session = try await phone.signIn()
        await #expect(throws: SessionError.signedOut) {
            try await session.accessToken(of: "dl_1", replacing: "access-1", code: "desktop.link_revoked")
        }
        #expect(try await session.start() == .signedOut(.revoked))
        #expect(phone.store.isEmpty)
        #expect(await phone.server.count(tokenPath) == 0)
    }

    @Test func aLateRevokedAnswerForAnOlderTokenDoesNotEndTheSession() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        _ = try await session.accessToken(of: "dl_1")
        let token = try await session.accessToken(of: "dl_1", replacing: "access-1", code: "desktop.link_revoked")
        #expect(token == "access-2")
    }

    @Test func anEarlierSignInGetsNoTokenOfTheNewOne() async throws {
        let session = try await phone.signIn()
        try await session.signOut()
        try await session.begin(phone.server.mintTokens())
        await #expect(throws: SessionError.signedOut) { try await session.accessToken(of: "dl_1") }
        await #expect(throws: SessionError.signedOut) {
            try await session.accessToken(of: "dl_1", replacing: "access-1", code: "desktop.link_revoked")
        }
        #expect(try await session.accessToken(of: "dl_2") == "access-2")
    }

    @Test func anExpiredLinkGoesToSignIn() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        await phone.server.fail(tokenPath, .answer(400, #"{"code": "desktop.invalid_grant"}"#))
        await #expect(throws: SessionError.signedOut) { try await session.accessToken(of: "dl_1") }
        #expect(try await session.start() == .signedOut(.expired))
    }

    @Test func signOutClearsThePhoneAndRevokesTheLink() async throws {
        let session = try await phone.signIn()
        #expect(try await session.signOut())
        #expect(await phone.server.linkIsRevoked)
        #expect(phone.store.isEmpty)
        #expect(try await session.start() == .signedOut(nil))
        await #expect(throws: SessionError.signedOut) { try await session.accessToken(of: "dl_1") }
    }

    @Test func signOutWithNoNetworkStillClearsThePhone() async throws {
        let session = try await phone.signIn()
        await phone.server.fail("/desktop/link/revoke", .requestIsLost)
        #expect(try await !session.signOut())
        #expect(phone.store.isEmpty)
    }

    @Test func aSignOutDuringARefreshStaysSignedOut() async throws {
        let session = try await phone.signIn()
        phone.clock.advance(3600)
        await phone.server.beforeAnswer { request in
            if request.path == tokenPath { _ = try? await session.signOut() }
        }
        await #expect(throws: SessionError.signedOut) { try await session.accessToken(of: "dl_1") }
        #expect(phone.store.isEmpty)
        #expect(try await session.start() == .signedOut(nil))
        #expect(await phone.server.linkIsRevoked)
    }

    @Test func aNewInstallClearsAnOldItem() async throws {
        _ = try await phone.signIn()
        let install = FakeInstallMarker(isSet: false)
        let session = PhoneSession(transport: phone.server, store: phone.store, install: install)
        #expect(try await session.start() == .signedOut(nil))
        #expect(phone.store.isEmpty)
        #expect(install.isSet)
    }

    @Test func aLockedPhoneIsNotASignOutAndNotANewInstall() async throws {
        _ = try await phone.signIn()
        let install = FakeInstallMarker(isSet: false)
        let session = PhoneSession(transport: phone.server, store: phone.store, install: install)
        phone.store.isLocked = true
        await #expect(throws: StoreLocked.self) { try await session.start() }
        #expect(!phone.store.isEmpty)
        #expect(!install.isSet)
        phone.store.isLocked = false
        install.set()
        #expect(try await session.start() == .signedIn(person))
    }

    @Test func anUnreadableItemGoesToSignIn() async throws {
        let session = PhoneSession(
            transport: phone.server, store: FakeTokenStore(Data("old".utf8)), install: phone.install)
        #expect(try await session.start() == .signedOut(nil))
    }

    @Test func aDeletedAccountEndsTheSessionWithoutARevoke() async throws {
        let session = try await phone.signIn()
        await session.accountWasDeleted("dl_1")
        #expect(try await session.start() == .signedOut(.accountDeleted))
        #expect(phone.store.isEmpty)
        #expect(await phone.server.requests.isEmpty)
    }
}

private actor Saved {
    private(set) var value: String?
    func set(_ new: String?) { value = new }
}
