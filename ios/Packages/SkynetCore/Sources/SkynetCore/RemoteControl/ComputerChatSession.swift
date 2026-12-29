import Foundation

/// The part of the relay client that a chat and its panels use.
public protocol ComputerRelay: Sendable {
    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data
    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates
}

extension RelayClient: ComputerRelay {}

/// Writes the commands of one chat. `ComputerChatEncoder` is the real one.
public protocol ComputerChatEncoding: Sendable {
    /// The name of the chat in the messages of the computer.
    var topic: String { get }
    /// Opens the chat with no id, and follows it from an event id.
    func follow(after lastEventID: String?) throws -> RemoteCommand
    func command(for action: ComputerChatAction) throws -> RemoteCommand
}

/// Reads the messages of one chat. `ComputerChatReducer` is the real one.
public protocol ComputerChatReducing: Sendable {
    associatedtype Transcript: Sendable

    var transcript: Transcript { get }
    var status: ComputerChatStatus { get }

    /// Replaces everything.
    mutating func load(_ snapshot: Data) throws
    /// Throws when the event does not continue the present state, or when it cannot be read.
    mutating func apply(id: String?, _ event: Data) throws
}

/// The complete state of a chat after a snapshot or an event.
public struct ComputerChatContent<Transcript: Sendable>: Sendable {
    /// Counts the loads, so that a reader can wait for the answer to its `reload`.
    public let load: Int
    public let transcript: Transcript
    public let status: ComputerChatStatus

    public init(load: Int, transcript: Transcript, status: ComputerChatStatus) {
        self.load = load
        self.transcript = transcript
        self.status = status
    }
}

/// One open chat on a computer: a snapshot, then its events. A gap loads a new snapshot.
public actor ComputerChatSession<Reducer: ComputerChatReducing> {
    public typealias Contents = AsyncThrowingStream<ComputerChatContent<Reducer.Transcript>, any Error>

    private struct Gap: Error {}

    private struct LostTakeBack {
        let action: ComputerChatAction
        let command: RemoteCommand
        let time: ContinuousClock.Instant
    }

    private let relay: any ComputerRelay
    private let encoder: any ComputerChatEncoding
    private let statusDelays: [Duration]
    private let lostCommandLife: Duration
    private var reducer: Reducer
    private var load = 0
    /// Gaps with no good event between them.
    private var gaps = 0
    private var runner: Task<Void, Never>?
    private var reader: Task<Void, any Error>?
    /// The take-backs with an unknown end, and when their answer got lost.
    private var lostTakeBacks: [LostTakeBack] = []

    /// - Parameters:
    ///   - statusDelays: The waits before each question about a command with no answer. The connection
    ///     needs some seconds to come back.
    ///   - lostCommandLife: How long after a lost answer a route can still bring the command.
    public init(
        relay: any ComputerRelay, encoder: any ComputerChatEncoding, reducer: Reducer,
        statusDelays: [Duration] = [.zero, .seconds(2), .seconds(5)], lostCommandLife: Duration = .seconds(65)
    ) {
        self.lostCommandLife = lostCommandLife
        self.statusDelays = statusDelays
        self.relay = relay
        self.encoder = encoder
        self.reducer = reducer
    }

    /// Follows the chat until the reader stops. A second call replaces the first one.
    public func contents() -> Contents {
        close()
        load += 1
        gaps = 0
        // Each value is complete, so a slow screen needs only the newest one.
        let (stream, continuation) = Contents.makeStream(bufferingPolicy: .bufferingNewest(1))
        let task = Task { await run(continuation) }
        runner = task
        continuation.onTermination = { [weak self] _ in
            task.cancel()
            Task { await self?.stop(task) }
        }
        return stream
    }

    /// Loads a new snapshot. Contents with the returned number, or a higher one, are from it.
    public func reload() -> Int {
        load += 1
        reader?.cancel()
        return load
    }

    /// Sends one time. When the answer is lost, it asks the computer what became of the command, and
    /// waits while the command runs. After `.answerLost` nobody knows, and the computer may have done the
    /// work.
    /// - Returns: What the computer answered. Nothing when only the state of the command is known.
    @discardableResult
    public func send(_ action: ComputerChatAction) async throws -> Data? {
        let command = try encoder.command(for: action)
        do {
            return try await relay.send(command, timeout: .seconds(60))
        } catch RelayFailure.answerLost {
            let time = ContinuousClock.now
            do {
                try await confirm(command)
            } catch RelayFailure.answerLost {
                if case .takeBack = action {
                    lostTakeBacks.append(LostTakeBack(action: action, command: command, time: time))
                }
                throw RelayFailure.answerLost
            }
            return nil
        }
    }

    /// The exact command of an action, so that the phone can keep it before it goes.
    public nonisolated func command(for action: ComputerChatAction) throws -> RemoteCommand {
        try encoder.command(for: action)
    }

    /// Sends this command like `send(_ action:)`. When the computer got the same command before, it does
    /// not run it again, and the answer is the one of the first time.
    @discardableResult
    public func send(_ command: RemoteCommand) async throws -> Data? {
        do {
            return try await relay.send(command, timeout: .seconds(60))
        } catch RelayFailure.answerLost, RelayFailure.refused(code: "in_progress", reason: _) {
            try await confirm(command)
            return nil
        } catch RelayFailure.refused(code: "result_unknown", reason: _) {
            throw RelayFailure.answerLost
        }
    }

    /// Asks one time what became of a command, and waits while the command runs.
    /// - Returns: False when nobody knows. It throws when the computer did not do the work.
    public func isDone(_ command: RemoteCommand) async throws -> Bool {
        guard let status = await end(of: command) else { return false }
        do {
            try check(status)
            return true
        } catch RelayFailure.answerLost { return false }
    }

    /// Asks about a take-back after `.answerLost`, until its end is known. It returns when the computer
    /// did it, and never sends it again. After a cancel, a later call can ask again.
    /// - Parameter relay: The connection of the computer now. The one of the command can be closed.
    /// - Throws: `.answerLost` when the computer itself does not know the end. `.unreachable` when the
    ///   computer never got the command.
    public func waitForLostTakeBack(_ action: ComputerChatAction, over relay: any ComputerRelay) async throws {
        guard let lost = lostTakeBacks.last(where: { $0.action == action }) else {
            throw RelayFailure.answerLost
        }
        defer {
            if !Task.isCancelled { lostTakeBacks.removeAll { $0.command.id == lost.command.id } }
        }
        while true {
            try await Task.sleep(for: statusDelays.last ?? .seconds(5))
            // The computer must say "not known" after the end of the command, not before it.
            let isOver = ContinuousClock.now - lost.time >= lostCommandLife
            guard let status = await self.status(of: lost.command, over: relay) else { continue }
            switch status.state {
            case .running: continue
            case .notKnown: if isOver { throw RelayFailure.unreachable }
            case .done, .refused: return try check(status)
            }
        }
    }

    private func confirm(_ command: RemoteCommand) async throws {
        for delay in statusDelays {
            try? await Task.sleep(for: delay)
            // A command that is not known can still arrive.
            if let status = await end(of: command) { return try check(status) }
        }
        throw RelayFailure.answerLost
    }

    /// Waits while the command runs. Nothing when its end is not known.
    private func end(of command: RemoteCommand) async -> RemoteCommandStatus? {
        var status = await self.status(of: command, over: relay)
        // The computer can still refuse a command that runs, for example after a wait for another one.
        while status?.state == .running {
            guard (try? await Task.sleep(for: statusDelays.last ?? .seconds(5))) != nil else { return nil }
            status = await self.status(of: command, over: relay)
        }
        return status?.state == .done || status?.state == .refused ? status : nil
    }

    private func status(of command: RemoteCommand, over relay: any ComputerRelay) async -> RemoteCommandStatus? {
        guard let answer = try? await relay.send(.status(of: command), timeout: .seconds(10)) else { return nil }
        return try? JSONDecoder().decode(RemoteCommandStatus.self, from: answer)
    }

    /// Throws when a command that ended did not work.
    private func check(_ status: RemoteCommandStatus) throws {
        if status.code == "ok" { return }
        let error = status.code.flatMap(RemoteControlError.init(rawValue:)) ?? .failed
        if error == .resultUnknown { throw RelayFailure.answerLost }
        throw RelayFailure(error, reason: status.reason ?? "")
    }

    private func close() {
        runner?.cancel()
        reader?.cancel()
        runner = nil
        reader = nil
    }

    private func stop(_ task: Task<Void, Never>) {
        if runner == task { close() }
    }

    private func run(_ contents: Contents.Continuation) async {
        while !Task.isCancelled {
            let number = load
            let reading = Task { try await read(number, contents) }
            reader = reading
            do {
                try await reading.value
                if number == load { return contents.finish() }
            } catch where Task.isCancelled || number != load {
                continue
            } catch is Gap {
                gaps += 1
                // A computer that sends the same bad event after each snapshot must not make a loop.
                if gaps == 3 { return contents.finish(throwing: RelayFailure.badEvent) }
                load += 1
            } catch {
                return contents.finish(throwing: error)
            }
        }
        // A new reader replaced this one.
        contents.finish()
    }

    private func read(_ number: Int, _ contents: Contents.Continuation) async throws {
        // The client gives no event before the snapshot.
        let updates = await relay.follow(encoder.topic) { [encoder] in try encoder.follow(after: $0) }
        for try await update in updates {
            try Task.checkCancellation()
            switch update {
            case .snapshot(let body, _):
                do { try reducer.load(body) } catch { throw RelayFailure.badEvent }
            case .event(let id, let body):
                do { try reducer.apply(id: id, body) } catch { throw Gap() }
                gaps = 0
            }
            contents.yield(ComputerChatContent(load: number, transcript: reducer.transcript, status: reducer.status))
        }
    }
}
