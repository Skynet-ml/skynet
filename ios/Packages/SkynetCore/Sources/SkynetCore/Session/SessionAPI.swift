import Foundation

/// One JSON call to the Skynet API. The transport owns the fixed host of the app variant.
public struct SessionRequest: Equatable, Sendable {
    public var method: String
    public var path: String
    public var body: Data?

    public init(method: String, path: String, body: Data? = nil) {
        self.method = method
        self.path = path
        self.body = body
    }
}

public struct SessionResponse: Equatable, Sendable {
    public var status: Int
    public var body: Data

    public init(status: Int, body: Data) {
        self.status = status
        self.body = body
    }
}

/// Sends the calls that need no access token: sign-in, refresh, revoke and the version check.
/// It throws only when no answer arrived.
public protocol SessionTransport: Sendable {
    func send(_ request: SessionRequest) async throws -> SessionResponse
}

/// The machine-readable part of an error answer. It leaves out the server's text on purpose,
/// so no screen can show it.
public struct ServerProblem: Decodable, Equatable, Sendable {
    public let code: String?
    public let retryAfter: Int?

    private enum CodingKeys: String, CodingKey { case code, params }
    private enum ParamKeys: String, CodingKey { case retryAfter = "retry_after" }

    public init(code: String?, retryAfter: Int? = nil) {
        self.code = code
        self.retryAfter = retryAfter
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        code = try? values.decode(String.self, forKey: .code)
        let params = try? values.nestedContainer(keyedBy: ParamKeys.self, forKey: .params)
        retryAfter = try? params?.decode(Int.self, forKey: .retryAfter)
    }

    /// Reads an error answer. An answer that is not JSON, such as a proxy page, has no code.
    public init(body: Data) {
        self = (try? JSONDecoder().decode(ServerProblem.self, from: body)) ?? ServerProblem(code: nil)
    }
}

/// The app as the server knows it. The redirect tells the production app from the staging app.
public struct PhoneClient: Sendable {
    public static let id = "skynet-mobile"

    let redirectURI: String
    let scope: String
    let deviceName: String

    public init(redirectURI: String, scope: String, deviceName: String) {
        self.redirectURI = redirectURI
        self.scope = scope
        self.deviceName = deviceName
    }
}

/// The answer of `POST /desktop/link/token`.
struct LinkTokens: Decodable, Sendable {
    struct Account: Decodable, Sendable {
        let email: String
        let name: String
    }

    let accessToken: String
    let expiresIn: Int
    let refreshToken: String
    let linkID: String
    let account: Account

    private enum CodingKeys: String, CodingKey {
        case accessToken = "access_token"
        case expiresIn = "expires_in"
        case refreshToken = "refresh_token"
        case linkID = "link_id"
        case account
    }
}

struct LinkCode: Decodable {
    let code: String
}

extension SessionRequest {
    static func startEmailSignIn(email: String) -> Self {
        post("/desktop/link/email/start", ["email": email])
    }

    static func verifyEmail(
        email: String, code: String, factor: SecondFactor?, challenge: String, client: PhoneClient
    ) -> Self {
        var body = [
            "email": email,
            "code": code,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": client.scope,
            "device_name": client.deviceName,
            "client_id": PhoneClient.id,
            "redirect_uri": client.redirectURI,
        ]
        switch factor {
        case .authenticator(let value): body["totp_code"] = value
        case .recovery(let value): body["recovery_code"] = value
        case nil: break
        }
        return post("/desktop/link/email/verify", body)
    }

    static func exchange(code: String, verifier: String, client: PhoneClient) -> Self {
        post("/desktop/link/token", [
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": client.redirectURI,
            "client_id": PhoneClient.id,
        ])
    }

    static func refresh(token: String, refreshID: String) -> Self {
        post("/desktop/link/token", [
            "grant_type": "refresh_token",
            "refresh_token": token,
            "refresh_id": refreshID,
        ])
    }

    static func revoke(token: String) -> Self {
        post("/desktop/link/revoke", ["token": token])
    }

    static let mobileConfig = Self(method: "GET", path: "/mobile/config")

    private static func post(_ path: String, _ body: [String: String]) -> Self {
        // A dictionary of strings always encodes.
        Self(method: "POST", path: path, body: try? JSONEncoder().encode(body))
    }
}
