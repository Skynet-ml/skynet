import Foundation

/// The network that the Runs feature needs. The app connects it to the shared, signed-in connection.
///
/// Contract for the implementation:
/// - It adds the host and the access token, and refreshes an expired token before it reports a `401`.
/// - It does not use a local cache. The server's `ETag` does not cover `pausable`, `resumable` or
///   the budget, so a cached answer can show a control that the server refuses.
/// - A send that fails with no HTTP answer throws; any thrown error reads as "no connection".
/// - It never repeats a `POST` by itself.
public protocol RunsConnection: Sendable {
    func send(_ request: RunsRequest) async throws -> RunsResponse

    /// Opens one server-sent event stream. A non-2xx answer throws `RunFailure(status:body:)`.
    /// The end of the sequence is the end of the connection. Cancellation closes the connection.
    func events(_ request: RunsRequest) async throws -> AsyncThrowingStream<RunsServerEvent, any Error>
}

public struct RunsRequest: Sendable, Equatable {
    public enum Method: String, Sendable {
        case get = "GET"
        case post = "POST"
    }

    public let method: Method
    /// The path and query after the API host, already percent-encoded.
    public let target: String

    init(_ method: Method = .get, _ path: [String], query: [(String, String?)] = []) {
        self.method = method
        // `+` stays out of the allowed set: the server reads a bare `+` in a query as a space.
        let allowed = CharacterSet(
            charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        func encode(_ text: String) -> String {
            text.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
        }
        let items = query.compactMap { name, value in value.map { "\(name)=\(encode($0))" } }
        let query = items.isEmpty ? "" : "?" + items.joined(separator: "&")
        target = "/" + path.map(encode).joined(separator: "/") + query
    }
}

public struct RunsResponse: Sendable {
    public let status: Int
    public let body: Data

    public init(status: Int, body: Data) {
        self.status = status
        self.body = body
    }
}

/// One event of a server-sent event stream, as the shared parser gives it.
public struct RunsServerEvent: Sendable {
    public let name: String
    public let data: Data
    public let id: String?

    public init(name: String, data: Data, id: String? = nil) {
        self.name = name
        self.data = data
        self.id = id
    }
}

public enum RunFailure: Error, Sendable, Equatable {
    /// No HTTP answer: the phone is offline or the server is out of reach.
    case unreachable
    /// The server answered with an error. `code` is its stable error code, never text for a person:
    /// the server's text can name prices, and the app must not show those.
    case refused(status: Int, code: String?)
    /// The answer is not JSON of the expected kind.
    case unreadable

    public init(status: Int, body: Data) {
        self = .refused(status: status, code: (try? RunJSON(data: body))?["code"].string)
    }

    public var isNotFound: Bool {
        if case .refused(404, _) = self { return true }
        return false
    }

    init(_ error: any Error) {
        self = error as? RunFailure ?? .unreachable
    }
}
