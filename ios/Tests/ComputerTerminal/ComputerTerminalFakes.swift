import Foundation

@testable import Skynet

/// A computer with terminals. It keeps each command that arrives, and a test sets what it answers.
@MainActor
final class FakeTerminalComputer: ComputerTerminalCommanding {
    enum Command: Equatable {
        case list
        case start(folder: String, ComputerTerminalSize)
        case open(String, ComputerTerminalSize)
        case send([UInt8])
        case resize(ComputerTerminalSize)
        case end(String)
    }

    private struct Held {
        let command: Command
        let answer: CheckedContinuation<Void, any Error>
    }

    var terminals: [ComputerTerminalInfo] = []
    /// The next command that fits throws this error.
    var errors: [(fits: (Command) -> Bool, error: any Error)] = []
    /// A command that fits waits for `answer`.
    var holds: (Command) -> Bool = { _ in false }
    private(set) var commands: [Command] = []
    /// The position of each `events` call.
    private(set) var reads: [Int?] = []
    private var held: [Held] = []
    private var streams: [AsyncThrowingStream<ComputerTerminalEvent, any Error>.Continuation] = []

    var sent: [[UInt8]] { commands.compactMap { if case .send(let input) = $0 { input } else { nil } } }
    var sentText: String { String(decoding: sent.joined(), as: UTF8.self) }
    var sizes: [ComputerTerminalSize] { commands.compactMap { if case .resize(let size) = $0 { size } else { nil } } }

    func fail(_ error: any Error, _ fits: @escaping (Command) -> Bool) { errors.append((fits, error)) }

    /// Answers the oldest command that waits.
    func answer(_ error: (any Error)? = nil) {
        let first = held.removeFirst()
        if let error { first.answer.resume(throwing: error) } else { first.answer.resume() }
    }

    var heldCommands: [Command] { held.map(\.command) }

    func emit(_ event: ComputerTerminalEvent, stream: Int? = nil) { streams[stream ?? streams.count - 1].yield(event) }
    func output(_ text: String, at start: Int) {
        emit(.output(.init(start: start, end: start + text.unicodeScalars.count, bytes: Array(text.utf8))))
    }
    func reload(_ text: String, at start: Int = 0) {
        emit(.reload(.init(start: start, end: start + text.unicodeScalars.count, bytes: Array(text.utf8))))
    }
    func closeStream(_ error: (any Error)? = nil) { streams[streams.count - 1].finish(throwing: error) }

    private func arrive(_ command: Command) async throws {
        commands.append(command)
        if holds(command) { try await withCheckedThrowingContinuation { held.append(Held(command: command, answer: $0)) } }
        if let index = errors.firstIndex(where: { $0.fits(command) }) { throw errors.remove(at: index).error }
    }

    func list() async throws -> [ComputerTerminalInfo] {
        let list = terminals
        try await arrive(.list)
        return list
    }

    func start(in folderID: String, size: ComputerTerminalSize) async throws -> ComputerTerminalInfo {
        let info = ComputerTerminalInfo(id: "t\(terminals.count + 1)", folderName: folderID)
        terminals.append(info)
        try await arrive(.start(folder: folderID, size))
        return info
    }

    func open(_ id: String, size: ComputerTerminalSize) async throws { try await arrive(.open(id, size)) }
    func send(_ input: [UInt8], to id: String) async throws { try await arrive(.send(input)) }
    func resize(_ id: String, to size: ComputerTerminalSize) async throws { try await arrive(.resize(size)) }

    func end(_ id: String) async throws {
        try await arrive(.end(id))
        terminals.removeAll { $0.id == id }
    }

    func events(
        of id: String, after position: Int?
    ) async -> AsyncThrowingStream<ComputerTerminalEvent, any Error> {
        reads.append(position)
        let (stream, continuation) = AsyncThrowingStream<ComputerTerminalEvent, any Error>.makeStream()
        streams.append(continuation)
        return stream
    }
}

@MainActor
final class FakeTerminalConfirming: ComputerTerminalConfirming {
    var error: UnlockFailure?
    var onConfirm: (() async -> Void)?
    private(set) var asked: [ComputerTerminalUse] = []

    func confirm(_ use: ComputerTerminalUse) async throws {
        asked.append(use)
        await onConfirm?()
        if let error { throw error }
    }
}

@MainActor
final class FakeTerminalScreen: ComputerTerminalScreen {
    weak var terminal: ComputerTerminal?
    var usesApplicationCursor = false
    var usesBracketedPaste = false
    private(set) var bytes: [UInt8] = []
    private(set) var parts: [[UInt8]] = []
    private(set) var resets = 0
    /// Runs inside `show`, like an answer of the library.
    var onShow: ((ComputerTerminal?) -> Void)?

    var text: String { String(decoding: bytes, as: UTF8.self) }

    func reset() {
        bytes = []
        resets += 1
    }

    func show(_ bytes: [UInt8]) {
        self.bytes += bytes
        parts.append(bytes)
        onShow?(terminal)
    }
}

@MainActor
final class FakeTerminalTime {
    var now = ContinuousClock.Instant.now
}

/// Lets the other tasks run until the condition is true. A test then checks the condition itself.
@MainActor
func waitUntil(_ condition: () -> Bool) async {
    for _ in 0..<2000 where !condition() { await Task.yield() }
}

/// Lets all tasks that can run come to a stop.
@MainActor
func settleTasks() async {
    for _ in 0..<50 { await Task.yield() }
}
