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

    private let relay: any ComputerRelay
    private let encoder: any ComputerChatEncoding
    private let statusDelays: [Duration]
    private var reducer: Reducer
    private var load = 0
    /// Gaps with no good event between them.
    private var gaps = 0
    private var runner: Task<Void, Never>?
    private var reader: Task<Void, any Error>?

    /// - Parameter statusDelays: The waits before each question about a command with no answer. The
    ///   connection needs some seconds to come back.
    public init(
        relay: any ComputerRelay, encoder: any ComputerChatEncoding, reducer: Reducer,
        statusDelays: [Duration] = [.zero, .seconds(2), .seconds(5)]
    ) {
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

    /// Sends one time. When the answer is lost, it asks the computer what became of the command. After
    /// `.answerLost` nobody knows, and the computer may have done the work.
    /// - Returns: The media ids of the files that a "take back" gives to this phone. They are empty when the
    ///   files are not from this phone, and when only the status of the command arrived.
    @discardableResult
    public func send(_ action: ComputerChatAction) async throws -> [String] {
        let command = try encoder.command(for: action)
        do {
            let answer = try await relay.send(command, timeout: .seconds(60))
            guard case .takeBack = action else { return [] }
            return (try? JSONDecoder().decode(TakenBack.self, from: answer))?.mediaIDs ?? []
        } catch RelayFailure.answerLost {
            try await confirm(command)
            return []
        }
    }

    private struct TakenBack: Decodable {
        let mediaIDs: [String]?

        enum CodingKeys: String, CodingKey { case mediaIDs = "media_ids" }
    }

    private func confirm(_ command: RemoteCommand) async throws {
        for delay in statusDelays {
            try? await Task.sleep(for: delay)
            guard let answer = try? await relay.send(.status(of: command), timeout: .seconds(10)),
                let status = try? JSONDecoder().decode(RemoteCommandStatus.self, from: answer)
            else { continue }
            switch status.state {
            // The chat shows how it ends.
            case .running: return
            // It can still arrive.
            case .notKnown: continue
            case .done, .refused:
                if status.code == "ok" { return }
                let error = status.code.flatMap(RemoteControlError.init(rawValue:)) ?? .failed
                if error == .resultUnknown { throw RelayFailure.answerLost }
                throw RelayFailure(error, reason: status.reason ?? "")
            }
        }
        throw RelayFailure.answerLost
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
            case .snapshot(let body):
                do { try reducer.load(body) } catch { throw RelayFailure.badEvent }
            case .event(let id, let body):
                do { try reducer.apply(id: id, body) } catch { throw Gap() }
                gaps = 0
            }
            contents.yield(ComputerChatContent(load: number, transcript: reducer.transcript, status: reducer.status))
        }
    }
}
