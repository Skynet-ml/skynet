import Foundation

/// The network that the chat needs. The app connects it to the shared, signed-in connection and its
/// parser of server-sent events.
///
/// Contract for the implementation:
/// - It adds the host and the access token, and refreshes an expired token before it reports a `401`.
/// - No HTTP answer throws. Each HTTP answer returns, also an error.
/// - It never repeats a request by itself.
/// - The end of `events` is the end of the connection. A broken connection throws there.
public protocol ChatConnection: Sendable {
    func send(_ request: ChatRequest) async throws -> ChatResponse
    func open(_ request: ChatRequest) async throws -> ChatStreamResponse
}

public struct ChatRequest: Sendable, Equatable {
    public var method: String
    /// The path after the API host, already percent-encoded.
    public var path: String
    public var headers: [String: String] = [:]
    public var body: Data?
}

public struct ChatResponse: Sendable {
    public var status: Int
    public var body: Data

    public init(status: Int, body: Data = Data()) {
        self.status = status
        self.body = body
    }
}

public struct ChatStreamResponse: Sendable {
    /// One server-sent event, as the parser gives it.
    public struct Event: Sendable {
        public var id: String?
        public var name: String
        public var data: String

        public init(id: String?, name: String, data: String) {
            self.id = id
            self.name = name
            self.data = data
        }
    }

    public var status: Int
    /// The headers, with their names in lower case.
    public var headers: [String: String]
    /// The answer's body when it is no event stream.
    public var body: Data
    public var events: AsyncThrowingStream<Event, any Error>

    public init(
        status: Int, headers: [String: String] = [:], body: Data = Data(),
        events: AsyncThrowingStream<Event, any Error> = AsyncThrowingStream { $0.finish() }
    ) {
        self.status = status
        self.headers = headers
        self.body = body
        self.events = events
    }
}

public enum ChatFailure: Error, Sendable, Equatable {
    /// No HTTP answer: the phone is offline, or the server is out of reach.
    case unreachable
    /// The server refused. `code` is its stable code. Its text is not for a person: it can name prices.
    case refused(status: Int, code: String?)
    /// The answer has another form than expected.
    case unreadable

    init(status: Int, body: Data) {
        let object = (try? JSONDecoder().decode(ChatJSON.self, from: body))?.object
        self = .refused(status: status, code: object?["code"]?.string)
    }
}
