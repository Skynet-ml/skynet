import Foundation
import Synchronization

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A server with one turn and its log of events. It answers without a network.
actor FakeChatServer: EventStreamConnection, ChatRequestSender {
    struct Broken: Error {}

    private(set) var requests: [URLRequest] = []
    private var log: [ServerSentEvent]
    /// How many events the next connections send before they break; after them, a connection sends all.
    private var cuts: [Int]
    /// A rejoin sends this many events that the client has already.
    private let repeats: Int
    private var refusals: [EventStreamError?] = []
    private var answers: [String: (status: Int, body: String)] = [:]
    /// The logs that the connections after the first one meet; the last one stays.
    private var nextLogs: [[ServerSentEvent]] = []
    /// The connections, counted from 0, that stay open after their events, as a live turn does.
    private let staysOpen: Set<Int>
    private var opened = 0
    nonisolated let connections = OpenConnections()

    /// Whether a cut connection fails. Else it only closes, as a server that stops does.
    private let cutsFail: Bool

    init(
        _ log: [ServerSentEvent], cuts: [Int] = [], cutsFail: Bool = true, repeats: Int = 0, staysOpen: Set<Int> = []
    ) {
        self.log = log.withTurnEnd
        self.cuts = cuts
        self.cutsFail = cutsFail
        self.repeats = repeats
        self.staysOpen = staysOpen
    }

    func answer(_ path: String, _ status: Int, _ body: String = "") { answers[path] = (status, body) }
    /// What the next connections throw; nil opens the stream.
    func refuse(_ refusals: [EventStreamError?]) { self.refusals = refusals }
    /// Each connection after the first one meets the next log.
    func replaceLogs(_ logs: [[ServerSentEvent]]) { nextLogs = logs.map(\.withTurnEnd) }

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        requests.append(request)
        guard let answer = answers[request.url?.path ?? ""] else { throw Broken() }
        return (answer.status, Data(answer.body.utf8))
    }

    func open(_ request: URLRequest) async throws -> EventStream {
        requests.append(request)
        if requests.count > 1, !nextLogs.isEmpty { log = nextLogs.removeFirst() }
        if !refusals.isEmpty, let refusal = refusals.removeFirst() { throw refusal }
        func number(_ id: String) -> Int? { id.split(separator: ":").last.flatMap { Int($0) } }
        let after = request.value(forHTTPHeaderField: "Last-Event-ID").flatMap(number) ?? 0
        let start = log.firstIndex { (number($0.lastEventID) ?? .max) > after } ?? log.count
        let events = log[(after == 0 ? 0 : max(0, start - repeats))...]
        let cut = cuts.isEmpty ? nil : cuts.removeFirst()
        let isLive = staysOpen.contains(opened)
        opened += 1
        let text = events.prefix(cut ?? events.count).map { event in
            (event.lastEventID.isEmpty ? "" : "id: \(event.lastEventID)\n")
                + "event: \(event.name)\ndata: \(event.data)\n\n"
        }.joined()
        let bytes = Array(text.utf8)
        // A few bytes at a time cuts characters and line ends in two.
        let chunks = AsyncThrowingStream<ArraySlice<UInt8>, any Error> { stream in
            for start in stride(from: 0, to: bytes.count, by: 7) {
                stream.yield(bytes[start..<min(start + 7, bytes.count)])
            }
            if !isLive { stream.finish(throwing: cut == nil || !cutsFail ? nil : Broken()) }
        }
        connections.open()
        return eventStream(from: chunks, onEnd: { [connections] in connections.close() })
    }
}

extension [ServerSentEvent] {
    /// The server's log ends each turn with `turn_end`. Most recorded streams are from a turn with no log.
    var withTurnEnd: [ServerSentEvent] {
        guard let last, last.number != nil, contains(where: { ["done", "error"].contains($0.name) }),
            last.name != "turn_end"
        else { return self }
        return self + [.turnEnd(after: last)]
    }
}

extension ServerSentEvent {
    static func turnEnd(after last: ServerSentEvent) -> ServerSentEvent {
        let number = last.number!
        let id = last.lastEventID.dropLast(String(number).count) + String(number + 1)
        return .init(name: "turn_end", data: "{}", lastEventID: String(id))
    }
}

/// Counts the connections that the client did not close yet.
final class OpenConnections: Sendable {
    private let counts = Mutex((now: 0, most: 0))

    var now: Int { counts.withLock { $0.now } }
    var most: Int { counts.withLock { $0.most } }

    func open() {
        counts.withLock {
            $0.now += 1
            $0.most = max($0.most, $0.now)
        }
    }

    func close() { counts.withLock { $0.now -= 1 } }
}
