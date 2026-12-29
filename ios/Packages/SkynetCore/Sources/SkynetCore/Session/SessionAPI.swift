import Foundation

/// One JSON call to the Skynet API. The transport owns the fixed host of the app variant.
public struct SessionRequest: Equatable, Sendable {
    public var method: String
    /// The path and the query, already percent-encoded. It starts with one slash.
    /// Only a `GET` without headers can have a full `https` address here.
    public var path: String
    public var body: Data?
    public var headers: [String: String]
    /// Seconds without an answer until the call fails.
    public var timeout: TimeInterval

    public init(
        method: String, path: String, body: Data? = nil, headers: [String: String] = [:], timeout: TimeInterval = 30
    ) {
        self.method = method
        self.path = path
        self.body = body
        self.headers = headers
        self.timeout = timeout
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

/// The network below the session. It adds no token: a signed-in screen uses `SignedInClient`.
/// It throws a `URLError`, and only when no answer arrived.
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
