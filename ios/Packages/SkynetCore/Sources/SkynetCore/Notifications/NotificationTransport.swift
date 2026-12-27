import Foundation

/// One sign-in of one person. A new sign-in of the same person has another `sessionID`,
/// because the server binds the device to the link and not only to the person.
public struct NotificationAccount: Hashable, Sendable {
    public let username: String
    public let sessionID: String

    public init(username: String, sessionID: String) {
        self.username = username
        self.sessionID = sessionID
    }
}

public struct NotificationRequest: Sendable {
    public let method: String
    /// Already percent-encoded.
    public let path: String
    public let query: [URLQueryItem]
    public let body: Data?
    /// The limit for the whole call, with a token refresh.
    public let timeout: TimeInterval
}

public enum NotificationTransportError: Error, Equatable {
    case status(Int)
    /// The session of the account is not the one that is signed in now.
    case otherAccount
}

/// The network. An implementation signs the request with the credentials of `account` only.
/// It throws `otherAccount` when that session is gone, and never uses the current session instead.
public protocol NotificationTransport: Sendable {
    /// Returns the body of a 2xx answer and throws `status` for each other answer.
    func send(_ request: NotificationRequest, as account: NotificationAccount) async throws -> Data
}

/// What the server knows about this phone.
public struct PushDevice: Hashable, Sendable, Encodable {
    public enum Environment: String, Sendable, Encodable {
        case sandbox, production
    }

    public let token: String
    public let environment: Environment
    public let locale: String
    public let appVersion: String

    enum CodingKeys: String, CodingKey {
        case token, environment, locale
        case appVersion = "app_version"
    }

    public static func hex(_ token: Data) -> String {
        token.map { String(format: "%02x", $0) }.joined()
    }
}

/// The notification routes, for one account.
struct NotificationClient: Sendable {
    let transport: any NotificationTransport
    let account: NotificationAccount

    func page(cursor: String?) async throws -> NotificationPage {
        try await decode(
            "GET", "/notifications", query: cursor.map { [URLQueryItem(name: "cursor", value: $0)] } ?? [])
    }

    func unreadCount() async throws -> Int {
        struct Counts: Decodable { let everything: Int }
        let counts: Counts = try await decode("GET", "/notifications/unread-count")
        return counts.everything
    }

    func markRead(_ id: String) async throws {
        try await send("POST", "/notifications/\(segment(id))/read")
    }

    func remove(_ id: String) async throws {
        try await send("DELETE", "/notifications/\(segment(id))")
    }

    func clear() async throws {
        try await send("DELETE", "/notifications")
    }

    func registerDevice(_ device: PushDevice) async throws {
        try await send("PUT", "/notifications/push/devices", body: JSONEncoder().encode(device))
    }

    /// Removes the device of this session. It has no token, because sign-out can come
    /// before iOS gives the token of this start.
    func removeDevice() async throws {
        try await send("DELETE", "/notifications/push/devices", timeout: 5)
    }

    func preferences() async throws -> PreferenceGrid {
        try await decode("GET", "/account/notification-preferences")
    }

    func updatePreferences(_ change: PreferenceGrid) async throws -> PreferenceGrid {
        try await decode("PATCH", "/account/notification-preferences", body: JSONEncoder().encode(change))
    }

    @discardableResult
    private func send(
        _ method: String, _ path: String, query: [URLQueryItem] = [], body: Data? = nil, timeout: TimeInterval = 30
    ) async throws -> Data {
        try await transport.send(
            NotificationRequest(method: method, path: path, query: query, body: body, timeout: timeout),
            as: account)
    }

    private func decode<Value: Decodable>(
        _ method: String, _ path: String, query: [URLQueryItem] = [], body: Data? = nil
    ) async throws -> Value {
        try await JSONDecoder().decode(Value.self, from: send(method, path, query: query, body: body))
    }

    private func segment(_ id: String) -> String {
        id.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-_"))) ?? ""
    }
}

/// Runs calls one after the other, so that a read never races a write.
struct SerialCalls {
    private var last: Task<Void, Never>?

    mutating func add<Value: Sendable>(
        _ call: @escaping @Sendable () async throws -> Value
    ) -> Task<Value, any Error> {
        let previous = last
        let task = Task {
            await previous?.value
            return try await call()
        }
        last = Task { _ = await task.result }
        return task
    }
}
