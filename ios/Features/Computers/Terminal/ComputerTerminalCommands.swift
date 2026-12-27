import Foundation

/// A terminal that this phone opened. The computer lists no other terminal.
struct ComputerTerminalInfo: Identifiable, Equatable, Sendable {
    let id: String
    /// The folder where the shell started.
    let folderName: String
}

struct ComputerTerminalSize: Equatable, Sendable {
    var columns: Int
    var rows: Int
}

/// A part of the output. The computer counts the positions; the phone only compares them.
struct ComputerTerminalOutput: Equatable, Sendable {
    let start: Int
    /// The position after this part.
    let end: Int
    /// A character can be cut between two parts.
    let bytes: [UInt8]
}

enum ComputerTerminalEvent: Equatable, Sendable {
    case output(ComputerTerminalOutput)
    /// The last 40,000 characters. They replace the screen.
    case reload(ComputerTerminalOutput)
    /// The output was too fast. The computer left out everything before this position.
    case skipped(to: Int)
    /// The connection is lost, and the relay client tries again by itself.
    case reconnecting
    case connected
    case ended(ComputerTerminalEnd)
}

/// Why a terminal ended.
enum ComputerTerminalEnd: CaseIterable, Equatable, Sendable {
    case shellExited
    case endedOnPhone
    case endedOnComputer
    /// 30 minutes with no input.
    case noInput
    case phoneRemoved
    case switchedOff
    case appQuit
    case other

    /// False when the computer took the permission back.
    var keepsOutput: Bool { self != .switchedOff && self != .phoneRemoved }
}

enum ComputerTerminalError: Error, Equatable {
    enum Refusal: Equatable, Sendable {
        case notAllowed
        /// 5 minutes with no input. The computer takes input again after `open`.
        case needsOpen
        case tooMany
        /// The terminal does not run now.
        case gone
        case tooFast
        case other
    }

    /// The command did not leave the phone.
    case notSent
    /// The command left the phone and no answer came. The computer may have done the work.
    case answerLost
    case refused(Refusal)
}

/// The `terminal` commands of one computer. Each error is a `ComputerTerminalError`.
///
/// No function repeats a command by itself. `list`, `start`, `open` and `end` need the command
/// key. `send` and `resize` need only the device key.
///
/// Each call ends: after 60 seconds, or at once when the connection is lost, with `.answerLost`. The
/// message of a call that ended must not reach the computer later. The next input waits for this.
protocol ComputerTerminalCommanding: Sendable {
    func list() async throws -> [ComputerTerminalInfo]
    func start(in folderID: String, size: ComputerTerminalSize) async throws -> ComputerTerminalInfo
    /// Opens a terminal that runs. The computer then takes input again.
    func open(_ id: String, size: ComputerTerminalSize) async throws
    /// The input has at most `ComputerTerminalInput.maxPartBytes`.
    func send(_ input: [UInt8], to id: String) async throws
    func resize(_ id: String, to size: ComputerTerminalSize) async throws
    func end(_ id: String) async throws
    /// Continues after a position, or starts with a reload when there is no position or the
    /// computer does not have it. The stream stays open while the connection comes back.
    func events(of id: String, after position: Int?) async -> AsyncThrowingStream<ComputerTerminalEvent, any Error>
}

enum ComputerTerminalUse: Equatable, Sendable {
    case list, open, end
}

/// Opens the command key with Face ID or the passcode. It throws `UnlockFailure`.
@MainActor
protocol ComputerTerminalConfirming {
    /// It asks at each `.open`. For the other uses it asks only when the key is closed.
    func confirm(_ use: ComputerTerminalUse) async throws
}

struct ComputerTerminalUnlock: ComputerTerminalConfirming {
    let computerID: String
    let unlock: ComputerUnlock

    func confirm(_ use: ComputerTerminalUse) async throws {
        if use == .open {
            try await unlock.askAgain(computerID)
        } else {
            try await unlock.unlock(computerID)
        }
    }
}

/// The terminal view of the library. It knows the modes that the program set.
@MainActor
protocol ComputerTerminalScreen: AnyObject {
    /// It gets the input, the size and the taps. The screen keeps it weak.
    var terminal: ComputerTerminal? { get set }
    var usesApplicationCursor: Bool { get }
    var usesBracketedPaste: Bool { get }
    /// Removes all output and sets each mode back.
    func reset()
    /// Shows output. An answer of the library to the program must reach `reported` before this returns.
    func show(_ bytes: [UInt8])
}
