import Foundation
import Testing
@testable import SkynetCore

/// Answers of the real server code, recorded with a test account. The tokens, ids and the person are replaced.
private enum Recorded {
    static let config = #"""
        {"minimum_version": "1.2.0"}
        """#
    static let linkCode = #"""
        {"code": "link-code-1", "expires_in": 60}
        """#
    static let tokens = #"""
        {"token_type": "Bearer", "access_token": "access-1", "expires_in": 3600,
        "refresh_token": "refresh-1", "refresh_expires_in": 2592000,
        "scope": "identity balance:read phone", "link_id": "dl_1",
        "account": {"email": "person@example.com", "name": "Person"}}
        """#
    static let wallet = #"""
        {"balance_cents": 0, "usage": [], "pricing": {"usage_markup": 1.055, "sandbox_markup": 1.0,
        "byok_fee_fraction": 0.0, "purchase_fee_rate": 0.054, "purchase_fee_fixed_cents": 30}}
        """#

    /// The path, the status, the code and the body of each refusal.
    static let problems: [(path: String, status: Int, code: String, body: String)] = [
        (
            "/desktop/link/email/verify", 400, "desktop.invalid_code",
            #"""
            {"type": "https://api.skynetml.com/errors/desktop.invalid_code",
            "title": "Desktop invalid code", "status": 400, "detail": "desktop.invalid_code",
            "instance": "/desktop/link/email/verify", "trace_id": "00000000000000000000000000000000",
            "error": "validation_error", "code": "desktop.invalid_code", "params": {}}
            """#
        ),
        (
            "/desktop/link/email/verify", 401, "desktop.two_factor_required",
            #"""
            {"type": "https://api.skynetml.com/errors/desktop.two_factor_required",
            "title": "Desktop two factor required", "status": 401, "detail": "desktop.two_factor_required",
            "instance": "/desktop/link/email/verify", "trace_id": "00000000000000000000000000000000",
            "error": "error", "code": "desktop.two_factor_required", "params": {"methods": "totp"}}
            """#
        ),
        (
            "/desktop/link/email/verify", 401, "accounts.invalid_second_factor",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.invalid_second_factor",
            "title": "Accounts invalid second factor", "status": 401,
            "detail": "That verification code is incorrect or has expired.",
            "instance": "/desktop/link/email/verify", "trace_id": "00000000000000000000000000000000",
            "error": "error", "code": "accounts.invalid_second_factor", "params": {}}
            """#
        ),
        (
            "/desktop/link/token", 400, "desktop.invalid_grant",
            #"""
            {"type": "https://api.skynetml.com/errors/desktop.invalid_grant",
            "title": "Desktop invalid grant", "status": 400, "detail": "desktop.invalid_grant",
            "instance": "/desktop/link/token", "trace_id": "00000000000000000000000000000000",
            "error": "validation_error", "code": "desktop.invalid_grant", "params": {}}
            """#
        ),
        (
            "/desktop/link/token", 401, "desktop.link_revoked",
            #"""
            {"type": "https://api.skynetml.com/errors/desktop.link_revoked",
            "title": "Desktop link revoked", "status": 401, "detail": "desktop.link_revoked",
            "instance": "/desktop/link/token", "trace_id": "00000000000000000000000000000000",
            "error": "error", "code": "desktop.link_revoked", "params": {}}
            """#
        ),
        (
            "/billing/wallet", 401, "desktop.token_expired",
            #"""
            {"type": "https://api.skynetml.com/errors/desktop.token_expired",
            "title": "Desktop token expired", "status": 401, "detail": "desktop.token_expired",
            "instance": "/billing/wallet", "trace_id": "00000000000000000000000000000000",
            "error": "error", "code": "desktop.token_expired", "params": {}}
            """#
        ),
        (
            "/billing/wallet", 401, "auth.invalid_token",
            #"""
            {"type": "https://api.skynetml.com/errors/auth.invalid_token", "title": "Auth invalid token",
            "status": 401, "detail": "Authentication token is invalid or expired.",
            "instance": "/billing/wallet", "trace_id": "00000000000000000000000000000000",
            "error": "error", "code": "auth.invalid_token", "params": {}}
            """#
        ),
        (
            "/account/delete", 400, "accounts.invalid_verification_code",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.invalid_verification_code",
            "title": "Accounts invalid verification code", "status": 400,
            "detail": "That confirmation code is incorrect or has expired.", "instance": "/account/delete",
            "trace_id": "00000000000000000000000000000000", "error": "validation_error",
            "code": "accounts.invalid_verification_code", "params": {}}
            """#
        ),
        (
            "/account/delete", 401, "accounts.two_factor_required",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.two_factor_required",
            "title": "Accounts two factor required", "status": 401,
            "detail": "Enter a verification code to finish signing in.", "instance": "/account/delete",
            "trace_id": "00000000000000000000000000000000", "error": "error",
            "code": "accounts.two_factor_required", "params": {"methods": "totp"}}
            """#
        ),
        (
            "/account/delete", 409, "accounts.deletion_runs_active",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.deletion_runs_active",
            "title": "Accounts deletion runs active", "status": 409,
            "detail": "accounts.deletion_runs_active", "instance": "/account/delete",
            "trace_id": "00000000000000000000000000000000", "error": "conflict",
            "code": "accounts.deletion_runs_active", "params": {}}
            """#
        ),
        (
            "/account/delete", 409, "accounts.deletion_image_active",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.deletion_image_active",
            "title": "Accounts deletion image active", "status": 409,
            "detail": "An image for a chat sandbox is being prepared now. Wait until it ends,
            then delete your account.", "instance": "/account/delete",
            "trace_id": "00000000000000000000000000000000", "error": "conflict",
            "code": "accounts.deletion_image_active", "params": {}}
            """#
        ),
        (
            "/account/delete", 503, "accounts.deletion_storage_unavailable",
            #"""
            {"type": "https://api.skynetml.com/errors/accounts.deletion_storage_unavailable",
            "title": "Accounts deletion storage unavailable", "status": 503,
            "detail": "Your account was not deleted: its stored run data could not be removed right now. Try again in a few minutes.",
            "instance": "/account/delete", "trace_id": "00000000000000000000000000000000",
            "error": "service_unavailable", "code": "accounts.deletion_storage_unavailable", "params": {}}
            """#
        ),
    ]
}

@Suite struct RecordedAnswersTests {
    private func decode<Value: Decodable>(_ text: String) throws -> Value {
        try JSONDecoder().decode(Value.self, from: Data(text.utf8))
    }

    @Test func theAnswersOfTheServerDecode() async throws {
        let tokens: LinkTokens = try decode(Recorded.tokens)
        #expect(tokens.accessToken == "access-1")
        #expect(tokens.refreshToken == "refresh-1")
        #expect(tokens.expiresIn == 3600)
        #expect(tokens.linkID == "dl_1")
        #expect(tokens.account.email == "person@example.com")
        let link: LinkCode = try decode(Recorded.linkCode)
        #expect(link.code == "link-code-1")
        #expect(try decode(Recorded.wallet) == BalanceState.empty)

        let server = FakeServer()
        await server.fail("/mobile/config", .answer(200, Recorded.config))
        #expect(await MinimumVersionCheck(transport: server).updateIsRequired(installed: "1.1.9") == true)
    }

    @Test(arguments: Recorded.problems.indices) func eachRefusalHasItsCode(index: Int) {
        let answer = Recorded.problems[index]
        #expect(ServerProblem(body: Data(answer.body.utf8)).code == answer.code)
    }

    @Test func theDeletionRefusalsHaveTheirTexts() async throws {
        // `accounts.two_factor_required` is not here: it is the next step and not a failure.
        let expected: [String: AccountDeletionState.Failure] = [
            "accounts.invalid_verification_code": .code(.invalidCode),
            "accounts.deletion_runs_active": .refused(.runsActive),
            "accounts.deletion_image_active": .refused(.imageActive),
            "accounts.deletion_storage_unavailable": .refused(.storageUnavailable),
        ]
        let refusals = Recorded.problems.filter { $0.path == "/account/delete" }
        #expect(refusals.count == expected.count + 1)
        for refusal in refusals {
            let server = FakeServer()
            let session = PhoneSession(
                transport: server, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
            try await session.begin(server.mintTokens())
            guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
            let flow = AccountDeletionFlow(
                client: SignedInClient(account: account, session: session, transport: server))
            _ = await flow.sendCode()
            await server.fail("/account/delete", .answer(refusal.status, refusal.body))
            #expect(await flow.submitCode("123456").failure == expected[refusal.code], "\(refusal.code)")
        }
    }
}
