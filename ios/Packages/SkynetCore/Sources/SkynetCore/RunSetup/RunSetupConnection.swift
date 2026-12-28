import Foundation

/// The network that the run setup needs. The app connects it to the shared, signed-in connection.
///
/// Contract for the implementation:
/// - It adds the host and the access token, and refreshes an expired token before it reports a `401`.
/// - It sends `idempotencyKey` as the `Idempotency-Key` header, and `body` as JSON.
/// - A send that fails with no HTTP answer throws; any thrown error reads as "no answer".
/// - It never repeats a `POST` by itself, and it does not use a local cache.
/// - It waits for an answer as long as `timeout` says.
public protocol RunSetupConnection: Sendable {
    func send(_ request: RunSetupRequest) async throws -> RunSetupResponse
}

public struct RunSetupRequest: Sendable, Equatable {
    public enum Method: String, Sendable {
        case get = "GET"
        case post = "POST"
        case put = "PUT"
        case delete = "DELETE"
    }

    public let method: Method
    /// The path and query after the API host, already percent-encoded.
    public let target: String
    public let body: Data?
    public let idempotencyKey: String?
    /// Seconds without an answer until the call fails.
    public let timeout: TimeInterval

    init(
        _ method: Method, _ path: [String], query: [(String, String?)] = [], body: [String: Any]? = nil,
        idempotencyKey: String? = nil, timeout: TimeInterval = 30
    ) throws(RunSetupFailure) {
        // `+` stays out of the allowed set: the server reads a bare `+` in a query as a space.
        let allowed = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        func encode(_ text: String) -> String {
            text.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        }
        let items = query.compactMap { name, value in value.map { "\(name)=\(encode($0))" } }
        self.method = method
        target =
            "/" + path.map(encode).joined(separator: "/")
            + (items.isEmpty ? "" : "?" + items.joined(separator: "&"))
        self.idempotencyKey = idempotencyKey
        self.timeout = timeout
        if let body {
            guard let data = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys]) else {
                throw .unreadable
            }
            self.body = data
        } else {
            self.body = nil
        }
    }
}

public struct RunSetupResponse: Sendable {
    public let status: Int
    public let body: Data

    public init(status: Int, body: Data) {
        self.status = status
        self.body = body
    }
}

public enum RunSetupFailure: Error, Sendable, Equatable {
    /// No HTTP answer: the phone is offline or the server is out of reach.
    case unreachable
    /// The server answered with an error. `code` is its stable error code, never text for a person:
    /// the server's text can name prices, and the app must not show those.
    case refused(status: Int, code: String?)
    /// The answer is not JSON of the expected kind.
    case unreadable

    public init(status: Int, body: Data) {
        self = .refused(status: status, code: (try? SetupJSON(data: body))?["code"].string)
    }

    init(_ error: any Error) {
        self = error as? RunSetupFailure ?? .unreachable
    }

    var isNotFound: Bool {
        if case .refused(404, _) = self { return true }
        return false
    }

    /// The person did not allow the work of the AI, or took it back on another device. The server did nothing.
    var isConsentMissing: Bool { self == .refused(status: 403, code: RunSetupContract.consent) }

    /// The server can have done the work of a `POST` with this result.
    var leavesResultOpen: Bool {
        switch self {
        case .unreachable, .unreadable: true
        case .refused(let status, _): status >= 500 || status == 408
        }
    }
}

/// The clock of the run setup. Tests replace it.
public struct RunSetupPace: Sendable {
    var sleep: @Sendable (_ seconds: Double) async throws -> Void

    public static let live = RunSetupPace(sleep: { try await Task.sleep(for: .seconds($0)) })
}

extension ChatFailure {
    init(_ failure: RunSetupFailure) {
        self =
            switch failure {
            case .unreachable: .unreachable
            case .refused(let status, let code): .refused(status: status, code: code)
            case .unreadable: .unreadable
            }
    }
}
