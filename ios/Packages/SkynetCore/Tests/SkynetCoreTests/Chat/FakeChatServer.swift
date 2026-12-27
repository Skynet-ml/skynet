import Foundation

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
    private var nextLog: [ServerSentEvent]?

    init(_ log: [ServerSentEvent], cuts: [Int] = [], repeats: Int = 0) {
        self.log = log
        self.cuts = cuts
        self.repeats = repeats
    }

    func answer(_ path: String, _ status: Int, _ body: String = "") { answers[path] = (status, body) }
    /// What the next connections throw; nil opens the stream.
    func refuse(_ refusals: [EventStreamError?]) { self.refusals = refusals }
    /// The second connection meets another log.
    func replaceLog(_ log: [ServerSentEvent]) { nextLog = log }

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        requests.append(request)
        guard let answer = answers[request.url?.path ?? ""] else { throw Broken() }
        return (answer.status, Data(answer.body.utf8))
    }

    func open(_ request: URLRequest) async throws -> EventStream {
        requests.append(request)
        if requests.count > 1, let nextLog { log = nextLog }
        if !refusals.isEmpty, let refusal = refusals.removeFirst() { throw refusal }
        func number(_ id: String) -> Int? { id.split(separator: ":").last.flatMap { Int($0) } }
        let after = request.value(forHTTPHeaderField: "Last-Event-ID").flatMap(number) ?? 0
        let start = log.firstIndex { (number($0.lastEventID) ?? .max) > after } ?? log.count
        let events = log[(after == 0 ? 0 : max(0, start - repeats))...]
        let cut = cuts.isEmpty ? nil : cuts.removeFirst()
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
            stream.finish(throwing: cut == nil ? nil : Broken())
        }
        return eventStream(from: chunks)
    }
}
