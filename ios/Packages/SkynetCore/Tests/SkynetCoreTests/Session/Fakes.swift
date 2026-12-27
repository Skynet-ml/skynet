import Foundation
@testable import SkynetCore

let testClient = PhoneClient(
    redirectURI: "skynet-ios-staging://link/callback", deviceName: "iPhone")

/// Stands in for SHA-256, which Foundation does not have on Linux.
func fakeChallenge(_ verifier: String) -> String { "challenge-of-" + verifier }

struct StoreLocked: Error {}

final class FakeClock: @unchecked Sendable {
    private let lock = NSLock()
    private var time = Date(timeIntervalSince1970: 1_800_000_000)

    var now: Date { lock.withLock { time } }
    func advance(_ seconds: TimeInterval) { lock.withLock { time += seconds } }
}

final class FakeTokenStore: TokenStore, @unchecked Sendable {
    private let lock = NSLock()
    private var data: Data?
    private var locked = false
    private var savesLeft = Int.max

    init(_ data: Data? = nil) { self.data = data }

    var isEmpty: Bool { lock.withLock { data == nil } }
    var isLocked: Bool {
        get { lock.withLock { locked } }
        set { lock.withLock { locked = newValue } }
    }

    var session: StoredSession? {
        lock.withLock { data.flatMap { try? JSONDecoder().decode(StoredSession.self, from: $0) } }
    }

    /// Lets `count` more saves pass; later saves fail.
    func allowSaves(_ count: Int) { lock.withLock { savesLeft = count } }

    func load() throws -> Data? {
        try lock.withLock {
            if locked { throw StoreLocked() }
            return data
        }
    }

    func save(_ data: Data) throws {
        try lock.withLock {
            if locked || savesLeft == 0 { throw StoreLocked() }
            savesLeft -= 1
            self.data = data
        }
    }

    /// Clears also when locked, as the Keychain can.
    func clear() throws { lock.withLock { data = nil } }
}

final class FakeInstallMarker: InstallMarker, @unchecked Sendable {
    private let lock = NSLock()
    private var value: Bool

    init(isSet: Bool) { value = isSet }

    var isSet: Bool { lock.withLock { value } }
    func set() { lock.withLock { value = true } }
}

/// Follows the server rules for a phone link: rotation, the refresh id, reuse detection and revoke.
actor FakeServer: SessionTransport {
    struct Refresh {
        var refreshID: String?
        var usedBy: String?
        var successor: String?
        var isSuperseded = false
    }

    enum Fault {
        case answerIsLost
        case requestIsLost
        case answer(Int, String)
    }

    var totpCode: String?
    var emailCode = "123456"
    var minimumVersion: String?
    private(set) var requests: [SessionRequest] = []
    private(set) var linkIsRevoked = false
    private(set) var liveAccessToken: String?
    private var faults: [String: Fault] = [:]
    private var refreshTokens: [String: Refresh] = [:]
    private var linkCode: (code: String, challenge: String)?
    private var minted = 0
    private var links = 0
    private var onRequest: (@Sendable (SessionRequest) async -> Void)?

    func set(totpCode: String) { self.totpCode = totpCode }
    func set(minimumVersion: String?) { self.minimumVersion = minimumVersion }
    /// Applies once, to the next call of `path`.
    func fail(_ path: String, _ fault: Fault) { faults[path] = fault }
    func beforeAnswer(_ action: @escaping @Sendable (SessionRequest) async -> Void) { onRequest = action }
    /// The server no longer knows the access token of the phone.
    func forgetAccessToken() { liveAccessToken = nil }
    func revokeLink() { linkIsRevoked = true }
    func count(_ path: String) -> Int { requests.filter { $0.path == path }.count }
    func bodies(_ path: String) -> [[String: String]] {
        requests.filter { $0.path == path }.map(Self.fields)
    }

    /// Makes a signed-in phone without the sign-in steps.
    func mintTokens() throws -> LinkTokens {
        linkIsRevoked = false
        links += 1
        return try JSONDecoder().decode(LinkTokens.self, from: mint().body)
    }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        requests.append(request)
        let fault = faults.removeValue(forKey: request.path)
        if case .requestIsLost = fault { throw URLError(.timedOut) }
        if case .answer(let status, let body) = fault {
            return SessionResponse(status: status, body: Data(body.utf8))
        }
        let response = answer(request)
        await onRequest?(request)
        // Leaves time for other callers to arrive while the request is open.
        try await Task.sleep(for: .milliseconds(20))
        if case .answerIsLost = fault { throw URLError(.timedOut) }
        return response
    }

    private static func fields(_ request: SessionRequest) -> [String: String] {
        request.body.flatMap { try? JSONDecoder().decode([String: String].self, from: $0) } ?? [:]
    }

    private func answer(_ request: SessionRequest) -> SessionResponse {
        let body = Self.fields(request)
        switch request.path {
        case "/desktop/link/email/start":
            return Self.json(200, #"{"expires_in": 600}"#)
        case "/desktop/link/email/verify":
            return verify(body)
        case "/desktop/link/token":
            return body["grant_type"] == "refresh_token" ? refresh(body) : exchange(body)
        case "/desktop/link/revoke":
            if refreshTokens[body["token"] ?? ""] != nil { linkIsRevoked = true }
            return Self.json(200, #"{"ok": true}"#)
        case "/mobile/config":
            return Self.json(200, #"{"minimum_version": \#(minimumVersion.map { "\"\($0)\"" } ?? "null")}"#)
        case "/billing/wallet":
            guard isSigned(request) else { return Self.problem(401, tokenProblem) }
            return Self.json(200, #"{"balance_cents": 250}"#)
        case "/account/delete":
            guard isSigned(request) else { return Self.problem(401, tokenProblem) }
            return delete(body)
        default:
            return Self.problem(404, "not_found")
        }
    }

    private func isSigned(_ request: SessionRequest) -> Bool {
        !linkIsRevoked && request.headers["Authorization"] == liveAccessToken.map { "Bearer \($0)" }
    }

    private var tokenProblem: String { linkIsRevoked ? "desktop.link_revoked" : "auth.invalid_token" }

    private func delete(_ body: [String: String]) -> SessionResponse {
        guard body["code"] == emailCode else { return Self.problem(400, "accounts.invalid_verification_code") }
        if let totpCode, body["totp_code"] != totpCode {
            return Self.problem(
                401, body["totp_code"] == nil ? "accounts.two_factor_required" : "accounts.invalid_second_factor")
        }
        return Self.json(200, #"{"deleted_rows": 1, "anonymized_rows": 0}"#)
    }

    private func verify(_ body: [String: String]) -> SessionResponse {
        guard body["client_id"] == "skynet-mobile", body["redirect_uri"] == testClient.redirectURI,
            body["scope"] == "identity balance:read phone",
            body["code_challenge_method"] == "S256", let challenge = body["code_challenge"]
        else { return Self.problem(400, "desktop.invalid_redirect") }
        guard body["code"] == emailCode else { return Self.problem(400, "desktop.invalid_code") }
        if let totpCode, body["totp_code"] != totpCode, body["recovery_code"] != "recover-me" {
            let isMissing = body["totp_code"] == nil && body["recovery_code"] == nil
            return isMissing
                ? Self.problem(401, "desktop.two_factor_required", params: #"{"methods": "totp"}"#)
                : Self.problem(401, "accounts.invalid_second_factor")
        }
        emailCode = "spent"
        minted += 1
        linkCode = ("link-code-\(minted)", challenge)
        return Self.json(200, #"{"code": "link-code-\#(minted)", "expires_in": 60}"#)
    }

    private func exchange(_ body: [String: String]) -> SessionResponse {
        guard let open = linkCode, open.code == body["code"],
            fakeChallenge(body["code_verifier"] ?? "") == open.challenge,
            body["client_id"] == "skynet-mobile", body["redirect_uri"] == testClient.redirectURI
        else {
            linkIsRevoked = true
            return Self.problem(400, "desktop.invalid_grant")
        }
        linkCode = nil
        linkIsRevoked = false
        links += 1
        return mint()
    }

    private func refresh(_ body: [String: String]) -> SessionResponse {
        guard body["refresh_id"]?.wholeMatch(of: /[A-Za-z0-9_-]{16,128}/) != nil else {
            return Self.json(422, #"{"status": 422, "detail": [], "error": "invalid_request"}"#)
        }
        guard let token = body["refresh_token"], var old = refreshTokens[token] else {
            return Self.problem(400, "desktop.invalid_grant")
        }
        if linkIsRevoked { return Self.problem(401, "desktop.link_revoked") }
        if old.isSuperseded { return reuse() }
        if let successor = old.successor {
            guard old.usedBy == body["refresh_id"], refreshTokens[successor]?.successor == nil else { return reuse() }
            refreshTokens[successor]?.isSuperseded = true
        }
        old.usedBy = body["refresh_id"]
        let response = mint()
        old.successor = "refresh-\(minted)"
        refreshTokens[token] = old
        return response
    }

    private func reuse() -> SessionResponse {
        linkIsRevoked = true
        return Self.problem(401, "desktop.link_revoked")
    }

    private func mint() -> SessionResponse {
        minted += 1
        refreshTokens["refresh-\(minted)"] = Refresh()
        liveAccessToken = "access-\(minted)"
        return Self.json(200, """
            {"token_type": "Bearer", "access_token": "access-\(minted)", "expires_in": 3600,
             "refresh_token": "refresh-\(minted)", "refresh_expires_in": 2592000, "scope": "identity",
             "link_id": "dl_\(links)", "account": {"email": "person@example.com", "name": "Person"}}
            """)
    }

    private static func json(_ status: Int, _ text: String) -> SessionResponse {
        SessionResponse(status: status, body: Data(text.utf8))
    }

    static func problem(_ status: Int, _ code: String, params: String = "{}") -> SessionResponse {
        json(status, #"{"status": \#(status), "detail": "Server text.", "code": "\#(code)", "params": \#(params)}"#)
    }
}
