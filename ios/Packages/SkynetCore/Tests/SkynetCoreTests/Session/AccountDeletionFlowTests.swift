import Foundation
import Testing
@testable import SkynetCore

@Suite struct AccountDeletionFlowTests {
    private let server = FakeServer()
    private let store = FakeTokenStore()

    private func open() async throws -> (PhoneSession, AccountDeletionFlow) {
        let session = PhoneSession(transport: server, store: store, install: FakeInstallMarker(isSet: true))
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        let client = SignedInClient(account: account, session: session, transport: server)
        return (session, AccountDeletionFlow(client: client))
    }

    @Test func aFreshCodeDeletesTheAccountAndEndsTheSession() async throws {
        let (session, flow) = try await open()
        #expect(await flow.sendCode().step == .code)
        #expect(await server.bodies("/desktop/link/email/start") == [["email": "person@example.com"]])
        #expect(await flow.submitCode("123 456").step == .deleted)
        #expect(try await session.start() == .signedOut(.accountDeleted))
        #expect(store.isEmpty)
    }

    @Test func noCodeMeansNoRequest() async throws {
        let (_, flow) = try await open()
        #expect(await flow.submitCode("123456").step == .explain)
        _ = await flow.sendCode()
        #expect(await flow.submitCode("12").failure == .code(.invalidCode))
        #expect(await server.count("/account/delete") == 0)
        #expect(await flow.submitCode("000000").failure == .code(.invalidCode))
        #expect(!store.isEmpty)
    }

    @Test func anAccountWithASecondFactorNeedsIt() async throws {
        await server.set(totpCode: "654321")
        let (_, flow) = try await open()
        _ = await flow.sendCode()
        let asked = await flow.submitCode("123456")
        #expect(asked.step == .secondFactor)
        #expect(asked.failure == nil)
        #expect(await flow.submitSecondFactor(.authenticator("111111")).failure == .code(.invalidSecondFactor))
        #expect(await flow.submitSecondFactor(.authenticator("654321")).step == .deleted)
    }

    @Test(arguments: [
        ("accounts.deletion_runs_active", .runsActive),
        ("accounts.deletion_image_active", .imageActive),
        ("accounts.deletion_storage_unavailable", .storageUnavailable),
        ("something.new", .failed),
    ] as [(String, AccountDeletionNotice)])
    func aRefusalKeepsTheAccountAndTheSession(code: String, notice: AccountDeletionNotice) async throws {
        let (session, flow) = try await open()
        _ = await flow.sendCode()
        await server.fail("/account/delete", .answer(409, #"{"code": "\#(code)"}"#))
        let state = await flow.submitCode("123456")
        #expect(state.step == .code)
        #expect(state.failure == .refused(notice))
        #expect(try await session.start() != .signedOut(.accountDeleted))
        #expect(await flow.submitCode("123456").step == .deleted)
    }

    @Test func aRefusedRefreshIsNotAMissingNetwork() async throws {
        let (_, flow) = try await open()
        _ = await flow.sendCode()
        await server.forgetAccessToken()
        await server.fail("/desktop/link/token", .answer(503, "{}"))
        #expect(await flow.submitCode("123456").failure == .code(.other))
    }

    @Test func aLateDeletionDoesNotEndANewerSession() async throws {
        let (session, flow) = try await open()
        _ = await flow.sendCode()
        let server = server
        await server.beforeAnswer { request in
            guard request.path == "/account/delete" else { return }
            _ = try? await session.signOut()
            try? await session.begin(server.mintTokens())
        }
        _ = await flow.submitCode("123456")
        guard case .signedIn(let account) = try await session.start() else {
            Issue.record("The new session ended")
            return
        }
        #expect(account.id == "dl_2")
    }

    @Test func noNetworkKeepsTheStep() async throws {
        let (_, flow) = try await open()
        await server.fail("/desktop/link/email/start", .requestIsLost)
        let state = await flow.sendCode()
        #expect(state.step == .explain)
        #expect(state.failure == .code(.offline))
    }
}
