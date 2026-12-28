import Foundation

/// One encrypted message from the computer, as the route carries it.
public struct RelayFrame: Equatable, Sendable {
    /// The id from which the route can continue. It is not authenticated.
    public let id: String?
    public let body: Data

    public init(id: String?, body: Data) {
        self.id = id
        self.body = body
    }
}

/// A way to one computer. The server route is the first one.
///
/// Both functions throw `RelayFailure`; each other error counts as `.unreachable`.
public protocol RemoteRoute: Sendable {
    /// Opens the event stream. It returns when the stream is open.
    ///
    /// The route throws `.eventExpired` when it cannot continue from `lastEventID`. It ends the
    /// stream when no heartbeat arrives in time, and when the task that reads it is cancelled.
    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error>

    /// Sends encrypted messages in this order. An error that is not a `RelayFailure` leaves
    /// open whether the messages arrived.
    func post(_ batch: [Data]) async throws
}
