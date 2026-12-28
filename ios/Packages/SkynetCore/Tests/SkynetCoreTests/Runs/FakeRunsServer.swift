import Foundation
import Testing

@testable import SkynetCore

/// A stand-in for the network. A test answers each request and drives each stream by hand.
@MainActor
final class FakeRunsServer: RunsConnection {
    final class Stream: @unchecked Sendable {
        let target: String
        let continuation: AsyncThrowingStream<RunsServerEvent, any Error>.Continuation
        private let lock = NSLock()
        private var closed = false
        var isClosed: Bool { lock.withLock { closed } }

        init(_ target: String, _ continuation: AsyncThrowingStream<RunsServerEvent, any Error>.Continuation) {
            self.target = target
            self.continuation = continuation
            continuation.onTermination = { [weak self] _ in self?.lock.withLock { self?.closed = true } }
        }

        func send(_ name: String, _ data: String) {
            continuation.yield(RunsServerEvent(name: name, data: Data(data.utf8)))
        }

        func drop() { continuation.finish() }
    }

    private(set) var requests: [String] = []
    private(set) var streams: [Stream] = []
    /// `nil` stands for no network.
    var answer: @MainActor (RunsRequest) async -> RunsResponse? = { _ in nil }
    var streamsWork = true
    var onStream: @MainActor (Stream) -> Void = { _ in }

    nonisolated func send(_ request: RunsRequest) async throws -> RunsResponse {
        guard let response = await reply(request) else { throw Offline() }
        return response
    }

    private func reply(_ request: RunsRequest) async -> RunsResponse? {
        requests.append("\(request.method.rawValue) \(request.target)")
        return await answer(request)
    }

    nonisolated func events(_ request: RunsRequest) async throws -> AsyncThrowingStream<RunsServerEvent, any Error> {
        try await open(request)
    }

    private func open(_ request: RunsRequest) throws -> AsyncThrowingStream<RunsServerEvent, any Error> {
        guard streamsWork else { throw Offline() }
        let (events, continuation) = AsyncThrowingStream<RunsServerEvent, any Error>.makeStream()
        let stream = Stream(request.target, continuation)
        streams.append(stream)
        onStream(stream)
        return events
    }

    func open(_ part: String) -> [Stream] { streams.filter { $0.target.contains(part) && !$0.isClosed } }

    struct Offline: Error {}
}

extension RunsResponse {
    static func ok(_ json: String) -> RunsResponse { RunsResponse(status: 200, body: Data(json.utf8)) }
    static func error(_ status: Int, _ code: String) -> RunsResponse {
        RunsResponse(status: status, body: Data(#"{"code":"\#(code)","detail":"Add funds for $5"}"#.utf8))
    }
}

/// A clock that moves only when the test says so. A sleeper waits for `wake()`.
@MainActor
final class RunsFakeClock {
    nonisolated let time = Time()
    private(set) var sleeps: [Double] = []
    private var waiting: [AsyncStream<Void>.Continuation] = []

    final class Time: @unchecked Sendable {
        private let lock = NSLock()
        private var date = Date(timeIntervalSince1970: 1_000_000)
        func now() -> Date { lock.withLock { date } }
        func advance(_ seconds: Double) { lock.withLock { date += seconds } }
    }

    var pace: RunPace {
        RunPace(now: { [time] in time.now() }, sleep: { [weak self] in try await self?.wait($0) })
    }

    private func wait(_ seconds: Double) async throws {
        sleeps.append(seconds)
        let (stream, continuation) = AsyncStream<Void>.makeStream()
        waiting.append(continuation)
        for await _ in stream {}
        try Task.checkCancellation()
    }

    func wake() {
        waiting.forEach { $0.finish() }
        waiting = []
    }
}

/// Holds an answer back until the test lets it go.
@MainActor
final class RunsGate {
    private var continuation: CheckedContinuation<Void, Never>?
    private var isOpen = false
    private(set) var isReached = false
    func pass() async {
        isReached = true
        if !isOpen { await withCheckedContinuation { continuation = $0 } }
    }
    func open() {
        isOpen = true
        continuation?.resume()
        continuation = nil
    }
}

@MainActor
func runsEventually(_ what: Comment, sourceLocation: SourceLocation = #_sourceLocation, _ check: () -> Bool) async {
    for _ in 0..<2000 {
        if check() { return }
        try? await Task.sleep(for: .milliseconds(1))
    }
    Issue.record(what, sourceLocation: sourceLocation)
}

/// Gives work that must not happen the time to happen.
func runsSettle() async {
    try? await Task.sleep(for: .milliseconds(40))
}

func runsJSON(_ text: String) -> RunJSON { try! RunJSON(data: Data(text.utf8)) }
