import Foundation

/// What the route gives.
public enum RelayFrame: Equatable, Sendable {
    /// One encrypted text of the computer. The route can continue from the id. The id is not authenticated.
    case message(id: String?, body: Data)
    /// Tells if the computer is connected. It comes first, and at each change.
    case computerOnline(Bool)
}

/// A way to one computer. The server route is the first one.
///
/// Both functions throw `RelayFailure`; each other error counts as `.unreachable`.
public protocol RemoteRoute: Sendable {
    /// Opens the event stream. It returns when the stream is open. With no id, the computer
    /// starts a new session.
    ///
    /// The route throws `.eventExpired` when it cannot continue from `lastEventID`. It ends the
    /// stream when no heartbeat arrives in time, and when the task that reads it is cancelled.
    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error>

    /// Sends encrypted messages in this order. An error that is not a `RelayFailure` leaves
    /// open whether the messages arrived.
    func post(_ batch: [Data]) async throws
}
