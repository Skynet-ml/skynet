import Foundation

/// What one text of the computer means for the connection.
public enum RelayMessage: Equatable, Sendable {
    /// The computer starts a session. The client posts this answer.
    case hello(answer: Data)
    /// The computer accepted the session. Commands work now.
    case ready
    /// What the computer allows. It comes after `ready`, and again after each change.
    case limits(RemoteLimits)
    /// The answer to a command.
    case answer(commandID: String, body: Data)
    /// The computer refused a command.
    case refusal(commandID: String, failure: RelayFailure)
    /// The present content of a topic. Events after `lastEventID` follow.
    case snapshot(topic: String, lastEventID: String?, body: Data)
    /// One change in a topic. With no id it is a complete state, and it can come again.
    case event(topic: String, id: String?, body: Data)
}

/// The encrypted session with one computer. `PairedRelaySession` is the real one.
///
/// The client makes a new value after each `end`.
public protocol RelaySession: AnyObject, Sendable {
    /// Signs a command with the key that its type needs, and encrypts it.
    func seal(_ command: RemoteCommand) async throws -> Data

    /// Verifies and decrypts a text. It throws `.badEvent`, `.sessionEnded`, `.keyChanged`
    /// or `.updateNeeded`. A text of an older session gives nothing.
    func open(_ body: Data) async throws -> [RelayMessage]

    /// Deletes the session keys.
    func end()
}
