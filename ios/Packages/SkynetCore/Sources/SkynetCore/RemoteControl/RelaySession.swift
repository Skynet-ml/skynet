import Foundation

/// One command for the computer. A repeat uses the same value, so it has the same id.
public struct RelayCommand: Equatable, Sendable {
    public let id: String
    public let type: String
    /// The encoded command. The relay client does not read it.
    public let body: Data

    public init(id: String = UUID().uuidString.lowercased(), type: String, body: Data) {
        self.id = id
        self.type = type
        self.body = body
    }
}

/// One decrypted and verified message from the computer.
public enum RelayMessage: Equatable, Sendable {
    /// The computer accepted the session. The keys are valid for `lifetime`.
    case ready(lifetime: Duration)
    /// The answer to a command.
    case answer(commandID: String, body: Data)
    /// The computer refused a command.
    case refusal(commandID: String, failure: RelayFailure)
    /// The present content of a topic. Events after `lastEventID` follow.
    case snapshot(topic: String, lastEventID: String?, body: Data)
    /// One change in a topic.
    case event(topic: String, id: String, body: Data)
    /// A message of an older session of this phone. The client skips it.
    case otherSession
}

/// The encrypted session. The pairing and protocol types fill it; the client has no crypto.
///
/// The client makes a new value for each session.
public protocol RemoteSession: AnyObject, Sendable {
    /// Makes the one-time keys and returns the first message, signed by the device key.
    /// It throws `.keyChanged` when the computer is not the paired one.
    func start() throws -> Data

    /// Signs a command with the key that its type needs, and encrypts it. It never asks the
    /// person: the command key must be unlocked before.
    func seal(_ command: RelayCommand) throws -> Data

    /// Verifies and decrypts a message. It throws `.badEvent`, `.sessionEnded`, `.keyChanged`
    /// or `.updateNeeded`.
    func open(_ body: Data) throws -> RelayMessage

    /// Deletes the session keys.
    func end()
}
