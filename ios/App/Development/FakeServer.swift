#if DEVELOPMENT
import Foundation
import SkynetCore

/// A server inside the app for the smoke test. Only development builds have it.
///
/// Launch arguments: `-fakeServer` turns it on. `-fakeMinimumVersion 9.0.0` refuses this version.
/// `-fakeWalletErrors billing.insufficient_funds:402,budget.below_minimum:409` answers each load of the wallet with
/// the next error and with a text of the real server that asks for money. The last error stays.
actor FakeServer: SessionTransport {
    static let code = "123456"

    private let minimumVersion: String?
    private var walletErrors: [(code: String, status: Int)]
    private var hasAIConsent = false

    static func environment(arguments: [String]) -> AppEnvironment? {
        guard arguments.contains("-fakeServer") else { return nil }
        func value(_ name: String) -> String? {
            arguments.firstIndex(of: name).flatMap { arguments.dropFirst($0 + 1).first }
        }
        let server = FakeServer(
            minimumVersion: value("-fakeMinimumVersion"),
            walletErrors: value("-fakeWalletErrors")?.split(separator: ",").compactMap { error in
                let parts = error.split(separator: ":")
                guard parts.count == 2, let status = Int(parts[1]) else { return nil }
                return (String(parts[0]), status)
            } ?? []
        )
        let session = PhoneSession(transport: server, store: MemoryStore(), install: MemoryStore())
        let client = PhoneClient(redirectURI: AppConfiguration.current.signInRedirect, deviceName: "iPhone")
        var environment = AppEnvironment(
            transport: server,
            session: session,
            makeSignInFlow: { SignInFlow(transport: server, session: session, client: client) },
            appVersion: Bundle.main.shortVersion
        )
        environment.computerStore = MemoryStore()
        #if DEBUG
        environment.computerKeys = .software
        #endif
        return environment
    }

    private init(minimumVersion: String?, walletErrors: [(code: String, status: Int)]) {
        self.minimumVersion = minimumVersion
        self.walletErrors = walletErrors
    }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        let body = request.body.flatMap { try? JSONDecoder().decode([String: String].self, from: $0) } ?? [:]
        switch request.path {
        case "/mobile/config":
            return Self.answer(200, ["minimum_version": minimumVersion.map { $0 as Any } ?? NSNull()])
        case "/desktop/link/email/start":
            return Self.answer(200, ["expires_in": 600])
        case "/desktop/link/email/verify":
            guard body["code"] == Self.code else { return Self.answer(400, ["code": "desktop.invalid_code"]) }
            return Self.answer(200, ["code": "link", "expires_in": 60])
        case "/desktop/link/token":
            return Self.answer(200, [
                "access_token": "access", "expires_in": 3600, "refresh_token": "refresh", "link_id": "link",
                "account": ["email": "person@example.com", "name": "Person"],
            ])
        case "/desktop/link/revoke":
            return Self.answer(200, ["ok": true])
        case "/billing/wallet":
            if let error = walletErrors.first {
                if walletErrors.count > 1 { walletErrors.removeFirst() }
                return Self.answer(error.status, [
                    "code": error.code, "detail": "Your balance is empty. Add funds to start an optimization.",
                ])
            }
            return Self.answer(200, ["balance_cents": 0])
        case "/ai-consent":
            if request.method != "GET" { hasAIConsent = request.method == "PUT" }
            return Self.answer(200, [
                "text_version": AIConsentModel.textVersion, "accepted": hasAIConsent, "accepted_version": NSNull(),
            ])
        case "/account/delete":
            guard body["code"] == Self.code else {
                return Self.answer(400, ["code": "accounts.invalid_verification_code"])
            }
            return Self.answer(200, ["deleted_rows": 1, "anonymized_rows": 0])
        default:
            return Self.answer(404, ["code": "not_found"])
        }
    }

    private static func answer(_ status: Int, _ body: [String: Any]) -> SessionResponse {
        SessionResponse(status: status, body: (try? JSONSerialization.data(withJSONObject: body)) ?? Data())
    }
}

/// Keeps the fake session out of the Keychain, so each start of the smoke test is a new one.
private final class MemoryStore: TokenStore, InstallMarker, @unchecked Sendable {
    private let lock = NSLock()
    private var data: Data?

    let isSet = true
    func set() {}
    func load() -> Data? { lock.withLock { data } }
    func save(_ data: Data) { lock.withLock { self.data = data } }
    func clear() { lock.withLock { data = nil } }
}
#endif
