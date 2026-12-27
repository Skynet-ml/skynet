import Foundation

public enum NotificationTransportError: Error, Equatable {
    case status(Int)
}

/// The network. An implementation signs the request with the credentials of `account` only.
/// When that session is gone it throws, and never uses the current session instead.
public protocol NotificationTransport: Sendable {
    /// Returns the body of a 2xx answer and throws `status` for each other answer.
    func send(_ request: SessionRequest, as account: SessionAccount) async throws -> Data
}

/// What the server knows about this phone.
public struct PushDevice: Hashable, Sendable, Encodable {
    public enum Environment: String, Sendable, Encodable {
        case sandbox, production

        /// The signing decides which of Apple's two push services gives the token, and not the build configuration.
        ///
        /// - Parameter profile: `embedded.mobileprovision` of the app. An app from the App Store has none.
        public init(profile: Data?) {
            // The file is a signed envelope around a property list in plain text.
            let text = profile.map { String(decoding: $0, as: UTF8.self) } ?? ""
            let isDevelopment = text.contains(/<key>aps-environment<\/key>\s*<string>development<\/string>/)
            self = isDevelopment ? .sandbox : .production
        }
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
    let account: SessionAccount

    func page(cursor: String?) async throws -> NotificationPage {
        try await decode("GET", "/notifications" + (cursor.map { "?cursor=\(encoded($0))" } ?? ""))
    }

    func unreadCount() async throws -> Int {
        struct Counts: Decodable { let everything: Int }
        let counts: Counts = try await decode("GET", "/notifications/unread-count")
        return counts.everything
    }

    func markRead(_ id: String) async throws {
        try await send("POST", "/notifications/\(encoded(id))/read")
    }

    func remove(_ id: String) async throws {
        try await send("DELETE", "/notifications/\(encoded(id))")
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
        _ method: String, _ path: String, body: Data? = nil, timeout: TimeInterval = 30
    ) async throws -> Data {
        try await transport.send(
            SessionRequest(method: method, path: path, body: body, timeout: timeout), as: account)
    }

    private func decode<Value: Decodable>(
        _ method: String, _ path: String, body: Data? = nil
    ) async throws -> Value {
        try await JSONDecoder().decode(Value.self, from: send(method, path, body: body))
    }

    private func encoded(_ text: String) -> String {
        text.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-_"))) ?? ""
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
