import Foundation

// The routes and the JSON of the phone session, by hand. The server side is `desktop_link.py`, `account_data.py`
// and the closed route list in `phone_auth.py`: it refuses a phone on each route that has no line there.

/// The app as the server knows it. The redirect tells the production app from the staging app.
public struct PhoneClient: Sendable {
    public static let id = "skynet-mobile"
    /// All scopes of a phone. Without `phone` the server refuses the wallet, the export and the deletion.
    public static let phoneScope = "identity balance:read phone"

    let redirectURI: String
    let scope: String
    let deviceName: String

    public init(redirectURI: String, scope: String = Self.phoneScope, deviceName: String) {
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
        let body = [
            "email": email,
            "code": code,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": client.scope,
            "device_name": client.deviceName,
            "client_id": PhoneClient.id,
            "redirect_uri": client.redirectURI,
        ]
        return post("/desktop/link/email/verify", body.merging(fields(factor)) { $1 })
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

    /// - Parameter refreshID: 16 to 128 letters, digits, `_` or `-`. For 24 hours the server gives a new pair for the
    ///   same token and id, while nobody used the lost pair.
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

    /// The code comes from `startEmailSignIn`. After a refusal the server still accepts the same code.
    static func deleteAccount(code: String, factor: SecondFactor?) -> Self {
        var request = post("/account/delete", ["code": code].merging(fields(factor)) { $1 })
        request.timeout = 120
        return request
    }

    /// Its answer decodes as `BalanceState`.
    public static let wallet = Self(method: "GET", path: "/billing/wallet")
    /// All data of the account, as one JSON file.
    public static let accountExport = Self(method: "GET", path: "/account/export?format=json", timeout: 300)

    /// Public. The server refuses this call when it has the token of a phone.
    static let mobileConfig = Self(method: "GET", path: "/mobile/config")

    private static func fields(_ factor: SecondFactor?) -> [String: String] {
        switch factor {
        case .authenticator(let code): ["totp_code": code]
        case .recovery(let code): ["recovery_code": code]
        case nil: [:]
        }
    }

    private static func post(_ path: String, _ body: [String: String]) -> Self {
        // A dictionary of strings always encodes.
        Self(method: "POST", path: path, body: try? JSONEncoder().encode(body))
    }
}
