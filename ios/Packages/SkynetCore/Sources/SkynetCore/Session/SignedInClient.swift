import Foundation

/// The network of a signed-in screen. It adds the access token, renews it once after a 401, and ends the
/// session when the link is revoked. The app then shows the sign-in screen by itself.
///
/// The client belongs to one sign-in. After a sign-out it throws `SessionError.signedOut`, so an old screen
/// never calls the server as another person.
public struct SignedInClient: Sendable {
    /// Only these codes are about the token. Another 401, such as a wrong second factor, goes to the caller.
    private static let tokenCodes: Set<String> = [
        "auth.invalid_token", "desktop.token_expired", PhoneSession.linkRevoked,
    ]

    public let account: SessionAccount
    private let session: PhoneSession
    private let transport: any SessionTransport

    public init(account: SessionAccount, session: PhoneSession, transport: any SessionTransport) {
        self.account = account
        self.session = session
        self.transport = transport
    }

    /// Returns each answer of the server, also an error. It throws when no answer arrived or the session ended.
    public func send(_ request: SessionRequest) async throws -> SessionResponse {
        let token = try await accessToken()
        let response = try await transport.send(request.signed(token))
        guard response.status == 401 else { return response }
        let code = ServerProblem(body: response.body).code
        guard let code, Self.tokenCodes.contains(code) else { return response }
        // The server refused the token before it did any work, so this repeat is safe for each method.
        return try await transport.send(request.signed(accessToken(replacing: token, code: code)))
    }

    /// Loads the file of a link that the server made. The link is the only proof: the call has no token, because
    /// the file can be on another host.
    public func download(_ link: String) async throws -> SessionResponse {
        try await transport.send(SessionRequest(method: "GET", path: link, timeout: 300))
    }

    /// For an event stream, which has its own connection. Send it as `Authorization: Bearer`.
    public func accessToken() async throws -> String {
        try await session.accessToken(of: account.id)
    }

    /// Returns the token for one more try after a 401.
    public func accessToken(replacing rejected: String, code: String?) async throws -> String {
        try await session.accessToken(of: account.id, replacing: rejected, code: code)
    }

    func accountWasDeleted() async {
        await session.accountWasDeleted(account.id)
    }
}

extension SessionRequest {
    fileprivate func signed(_ token: String) -> Self {
        var signed = self
        signed.headers["Authorization"] = "Bearer \(token)"
        return signed
    }
}

/// Why a screen has no content. It never holds the server's text.
public enum RequestFailure: Error, Equatable, Sendable {
    /// No answer arrived.
    case offline
    case money(MoneyNotice)
    case server

    public init(_ response: SessionResponse) {
        let notice = MoneyNotice(code: ServerProblem(body: response.body).code, status: response.status)
        self = notice.map(Self.money) ?? .server
    }

    /// For the `catch` after `SignedInClient.send`. Only a `URLError` is about the network: a refused refresh or
    /// an answer that does not decode came from the server.
    public init(thrown error: any Error) {
        self = error as? RequestFailure ?? (error is URLError ? .offline : .server)
    }

    /// The key of the text that the screen shows.
    public var textKey: String {
        switch self {
        case .offline: "errors.network"
        case .money(let notice): notice.rawValue
        case .server: "errors.server"
        }
    }
}
