import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Sends one request that has a short JSON answer. `EventStreamConnection` is only for streams.
///
/// No HTTP answer throws. Each HTTP answer returns, also an error. It never repeats a request by itself.
public protocol ChatRequestSender: Sendable {
    func send(_ request: URLRequest) async throws -> (status: Int, body: Data)
}

public enum ChatFailure: Error, Sendable, Equatable {
    /// No HTTP answer: the phone is offline, or the server is out of reach.
    case unreachable
    /// The server refused. `code` is its stable code; a refused stream has none, as the connection gives
    /// only the status. The server's text is not for a person: it can name prices.
    case refused(status: Int, code: String?)
    /// The answer has another form than expected.
    case unreadable

    init(status: Int, body: Data) {
        let object = (try? JSONDecoder().decode(ChatJSON.self, from: body))?.object
        self = .refused(status: status, code: object?["code"]?.string)
    }
}
