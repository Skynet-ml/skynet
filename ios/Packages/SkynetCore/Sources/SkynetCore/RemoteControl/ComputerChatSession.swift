import Foundation

/// The part of the relay client that a chat and its panels use.
public protocol ComputerRelay: Sendable {
    func send(_ command: RelayCommand, timeout: Duration) async throws -> Data
    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates
}

extension RelayClient: ComputerRelay {}

/// Writes the commands of one chat. The protocol types fill it.
public protocol ComputerChatEncoding: Sendable {
    /// The name of the chat in the messages of the computer.
    var topic: String { get }
    /// Opens the chat with no id, and follows it from an event id.
    func follow(after lastEventID: String?) -> RelayCommand
    func command(for action: ComputerChatAction) throws -> RelayCommand
}

/// Reads the messages of one chat. The reducer of the chat stream fills it, so there is no
/// second one here.
public protocol ComputerChatReducing: Sendable {
    associatedtype Transcript: Sendable

    var transcript: Transcript { get }
    var status: ComputerChatStatus { get }

    /// Replaces everything.
    mutating func load(_ snapshot: Data) throws
    /// Throws when the event does not continue the present state, or when it cannot be read.
    mutating func apply(id: String, _ event: Data) throws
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
    private var reducer: Reducer
    private var load = 0
    /// Gaps with no good event between them.
    private var gaps = 0
    private var runner: Task<Void, Never>?
    private var reader: Task<Void, any Error>?

    public init(relay: any ComputerRelay, encoder: any ComputerChatEncoding, reducer: Reducer) {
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

    /// Sends one time. After `.answerLost` the computer may have done the work.
    public func send(_ action: ComputerChatAction) async throws {
        _ = try await relay.send(encoder.command(for: action), timeout: .seconds(60))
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
    }

    private func read(_ number: Int, _ contents: Contents.Continuation) async throws {
        // The computer still sends events of an earlier follow until the snapshot. The client then
        // knows an event id, but only a snapshot can start this load.
        let isLoaded = Flag()
        let updates = await relay.follow(encoder.topic) { [encoder] in
            encoder.follow(after: isLoaded.isSet ? $0 : nil)
        }
        for try await update in updates {
            try Task.checkCancellation()
            switch update {
            case .snapshot(let body):
                do { try reducer.load(body) } catch { throw RelayFailure.badEvent }
                isLoaded.set()
            case .event(let id, let body):
                guard isLoaded.isSet else { continue }
                do { try reducer.apply(id: id, body) } catch { throw Gap() }
                gaps = 0
            }
            contents.yield(ComputerChatContent(load: number, transcript: reducer.transcript, status: reducer.status))
        }
    }
}

private final class Flag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false

    var isSet: Bool { lock.withLock { value } }
    func set() { lock.withLock { value = true } }
}
