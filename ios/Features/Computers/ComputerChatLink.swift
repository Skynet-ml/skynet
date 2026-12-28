import Foundation
import SkynetCore

/// One chat on a computer. The adapter has a `ComputerChatSession` and the relay client of the
/// computer. Errors are `RelayFailure`.
@MainActor
protocol ComputerChatLink<Transcript> {
    associatedtype Transcript: Sendable

    /// The panels send their own commands with it.
    var relay: any ComputerRelay { get }

    func states() async -> AsyncStream<RelayState>
    /// Gives the limits of the computer at the start and after each change.
    func policies() async -> AsyncStream<ComputerPolicy>
    func contents() async -> AsyncThrowingStream<ComputerChatContent<Transcript>, any Error>
    /// Asks for a new snapshot and returns the number of its load.
    func reload() async -> Int
    /// Gives the answer of the computer, or nothing when only the state of the command is known.
    func send(_ action: ComputerChatAction) async throws -> Data?
    /// The exact command of an action, so that the phone can keep it before it goes.
    func command(for action: ComputerChatAction) throws -> RemoteCommand
    /// Sends this command. The computer runs an id one time.
    func send(_ command: RemoteCommand) async throws -> Data?
    /// Asks what became of a command. False when nobody knows. It throws when the computer did not do it.
    func isDone(_ command: RemoteCommand) async throws -> Bool
    /// After `.answerLost`, returns when the computer says that it did the take-back.
    func waitForLostTakeBack(_ action: ComputerChatAction) async throws
    /// Connects, or tries again at once.
    func start() async
}

/// The files of a draft. The attachments panel sets it in the context of the panels.
@MainActor
protocol ComputerDraftFiles: AnyObject {
    var mediaIDs: [String] { get }
    /// Every file is on the computer.
    var isReady: Bool { get }
    /// Takes the files with these ids out of the draft, because they went with a text. A file that the
    /// person added later stays.
    func remove(mediaIDs: [String])
}

extension ComputerUnlock {
    /// Asks the person each time, also while the key is open.
    func askAgain(_ computerID: String) async throws {
        lock()
        try await unlock(computerID)
    }
}
