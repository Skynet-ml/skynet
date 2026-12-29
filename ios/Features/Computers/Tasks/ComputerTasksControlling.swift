import Foundation

/// A subagent or a background command of a computer chat.
struct ComputerTask: Identifiable, Equatable, Sendable {
    enum Kind: Equatable, Sendable { case subagent, command }
    enum State: String, Decodable, Sendable {
        case running, done, failed, stopped
        /// Its program ended first, so nobody knows the result.
        case lost
    }

    let id: String
    var kind: Kind
    /// Empty when the computer knows no name.
    var name: String
    var state: State
    var startedAt: Date?
    var lastLine: String
    var canStop: Bool
}

struct ComputerTaskList: Equatable, Sendable {
    /// Every running task first, then the newest ended ones.
    var tasks: [ComputerTask]
    /// The computer left out older ended tasks.
    var isCut: Bool
}

enum ComputerTasksError: Error, Equatable {
    /// No answer came. The computer may have the command or not.
    case connectionLost
    /// The computer refused the command with this code.
    case refused(String)
    /// The person did not open the command key, so nothing was sent.
    case locked(UnlockFailure)
    /// The key is closed, and this read may not ask the person. The phone keeps what it shows.
    case keyClosed
}

/// Lists and stops the tasks of one chat on the computer. Each error is a `ComputerTasksError`.
/// A list with `asks: false` never asks for Face ID. With a closed key it throws `keyClosed`.
protocol ComputerTasksControlling: Sendable {
    func list(asks: Bool) async throws -> ComputerTaskList
    /// Stops one task and returns how it ended. A task that ended before keeps its own end.
    func stop(_ id: String) async throws -> ComputerTask.State
}
