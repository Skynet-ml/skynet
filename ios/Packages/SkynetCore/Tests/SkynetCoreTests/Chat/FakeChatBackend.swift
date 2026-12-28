import Foundation
import Testing

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// The chat routes with one stored chat, its running turn and a list. A test changes them between requests.
@MainActor
final class FakeChatBackend: ChatRequestSender, EventStreamConnection {
    struct Offline: Error {}

    final class Stream {
        let turnID: String
        let after: String?
        private let events: EventStream.Continuation
        private var last: ServerSentEvent?

        init(_ turnID: String, _ after: String?, _ events: EventStream.Continuation) {
            (self.turnID, self.after, self.events) = (turnID, after, events)
        }

        func send(_ event: ServerSentEvent) {
            last = event
            events.yield(event)
        }

        /// The turn is over, and its reply is stored.
        func endTurn() {
            send(.turnEnd(after: last!))
            close()
        }

        /// Only the connection ends.
        func close() { events.finish() }
        func drop() { events.finish(throwing: Offline()) }
    }

    var isOnline = true
    private(set) var requests: [String] = []
    private(set) var bodies: [ChatJSON] = []

    // The open chat.
    var rows: [ChatJSON] = []
    var title = "Fix the test"
    var version = 1
    var turnID: String?
    /// The messages from this one on can still change.
    var openFrom: Int?
    var detailStatus = 200
    /// Holds an answer of the detail route back, or changes something before it.
    var beforeDetail: @MainActor (_ query: [String: String]) async -> Void = { _ in }

    // The running turn.
    /// The events that a new connection gets at once. With `endsStreams`, the end of the turn follows them.
    var log: [ServerSentEvent] = []
    var streamStatus = 200
    /// The server has a new log of the turn, or lost the old one: a join after an id gets 410.
    var refusesOldIDs = false
    var endsStreams = true
    private(set) var streams: [Stream] = []

    // The list.
    var chats: [String] = []
    var activity: [String: String] = [:]
    var titles: [String: String] = [:]
    var pinned: Set<String> = []
    /// With a time for each chat, the list has the order of the server: pinned chats first, then the newest.
    var updatedAt: [String: Date] = [:]
    var beforeList: @MainActor (_ query: [String: String]) async -> Void = { _ in }
    var changeStatus = 200
    /// Holds a rename or a delete back, or changes something before its answer.
    var beforeChange: @MainActor (_ method: String, _ id: String) async -> Void = { _, _ in }

    var source: CloudChatSource {
        let host = URL(string: "https://api.example.com")!
        return CloudChatSource(
            conversationID: "c-1", history: ChatHistoryClient(host: host, sender: self),
            client: ChatClient(host: host, streams: self, sender: self, pause: { _ in }))
    }

    nonisolated func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        let (status, body) = try await answer(request)
        return (status, body == .null ? Data() : try JSONEncoder().encode(body))
    }

    private func answer(_ request: URLRequest) async throws -> (Int, ChatJSON) {
        let url = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)!
        let query = Dictionary(uniqueKeysWithValues: (url.queryItems ?? []).map { ($0.name, $0.value ?? "") })
        requests.append("\(request.httpMethod!) \(url.path)\(url.percentEncodedQuery.map { "?\($0)" } ?? "")")
        guard isOnline else { throw Offline() }
        if let body = request.httpBody { bodies.append(try JSONDecoder().decode(ChatJSON.self, from: body)) }
        let id = url.path.split(separator: "/").last.map(String.init) ?? ""
        let title = bodies.last
        switch (request.httpMethod!, id) {
        case ("GET", "conversations"):
            // Python counts code points.
            guard (query["q"] ?? "").unicodeScalars.count <= 200 else { return (422, .object([:])) }
            let found = sortedChats.filter { matches($0, query["q"]) }
            let answer = found.dropFirst(Int(query["offset"]!)!).prefix(Int(query["limit"]!)!).map(row)
            await beforeList(query)
            return (200, .array(answer))
        case ("PATCH", _):
            await beforeChange("PATCH", id)
            guard changeStatus == 200 else { return (changeStatus, .object(["code": .string("x")])) }
            titles[id] = title?.object?["title"]?.string
            return (200, row(id))
        case ("DELETE", _):
            await beforeChange("DELETE", id)
            guard changeStatus < 300 else { return (changeStatus, .object(["code": .string("x")])) }
            chats.removeAll { $0 == id }
            return (204, .null)
        default:
            let answer = detail(query)
            await beforeDetail(query)
            return answer
        }
    }

    var sortedChats: [String] {
        guard !updatedAt.isEmpty else { return chats }
        return chats.sorted { left, right in
            if pinned.contains(left) != pinned.contains(right) { return pinned.contains(left) }
            return updatedAt[left]! > updatedAt[right]!
        }
    }

    private func matches(_ id: String, _ search: String?) -> Bool {
        search.map { (titles[id] ?? "Chat \(id)").localizedCaseInsensitiveContains($0) } ?? true
    }

    private func row(_ id: String) -> ChatJSON {
        .object([
            "id": .string(id), "title": .string(titles[id] ?? "Chat \(id)"), "pinned": .bool(pinned.contains(id)),
            "updated_at": .string(updatedAt[id].map { $0.formatted(.iso8601) } ?? "2026-12-27T10:00:00.250000Z"), "activity": .string(activity[id] ?? "idle"),
        ])
    }

    /// The paged detail route (SKY-1717): the newest messages before `before_id`, oldest first.
    private func detail(_ query: [String: String]) -> (Int, ChatJSON) {
        guard detailStatus == 200 else { return (detailStatus, .object(["code": .string("x")])) }
        let end = query["before_id"].flatMap { before in
            rows.firstIndex { $0.object!["id"]?.int.map(String.init) == before }
        }
        if query["before_id"] != nil, end == nil {
            return (404, .object(["code": .string("agent.conversation.message_not_found")]))
        }
        let earlier = rows[..<(end ?? rows.count)]
        let page = earlier.suffix(Int(query["limit"]!)!)
        return (
            200,
            .object([
                "id": .string("c-1"), "title": .string(title), "updated_at": .string("v\(version)"),
                "messages": .array(Array(page)), "has_more": .bool(page.count < earlier.count),
                "turn_id": .text(turnID), "open_from": .count(openFrom),
            ])
        )
    }

    nonisolated func open(_ request: URLRequest) async throws -> EventStream { try await openStream(request) }

    private func openStream(_ request: URLRequest) throws -> EventStream {
        let after = request.value(forHTTPHeaderField: "Last-Event-ID")
        requests.append("GET \(request.url!.path)" + (after.map { " after \($0)" } ?? ""))
        guard isOnline else { throw Offline() }
        guard streamStatus == 200 else { throw EventStreamError.status(streamStatus) }
        if refusesOldIDs, after != nil { throw EventStreamError.status(410) }
        let (events, continuation) = EventStream.makeStream()
        let stream = Stream(request.url!.pathComponents.dropLast().last!, after, continuation)
        streams.append(stream)
        func number(_ id: String) -> Int { Int(id.split(separator: ":").last!)! }
        if after == nil, let last = log.last?.number {
            continuation.yield(.init(name: "turn_replay", data: #"{"last":\#(last)}"#, lastEventID: ""))
        }
        let log = endsStreams ? log.withTurnEnd : log
        for event in log where after.map({ number(event.lastEventID) > number($0) }) ?? true { stream.send(event) }
        if endsStreams { stream.close() }
        return events
    }

    func detailRequests() -> [String] { requests.filter { $0.contains("/agent/conversations/") } }

    // MARK: Stored messages

    /// Whole turns with the message ids from `first`.
    nonisolated static func turns(_ count: Int, first: Int = 1) -> [ChatJSON] {
        (0..<count).flatMap { turn in
            [
                message(first + 2 * turn, "user", "Question \(turn)"),
                message(first + 2 * turn + 1, "assistant", "Answer \(turn)", ["model": .string("acme/large")]),
            ]
        }
    }

    nonisolated static func message(
        _ id: Int, _ role: String, _ text: String, _ more: [String: ChatJSON] = [:]
    ) -> ChatJSON {
        .object(
            [
                "id": .integer(Int64(id)), "role": .string(role), "content": .string(text),
                "created_at": .string("2026-12-27T10:00:00Z"),
            ].merging(more) { $1 })
    }
}

/// A clock that moves only when the test says so. A sleeper waits for `wake()`.
@MainActor
final class FakeChatClock {
    nonisolated static let start = Date(timeIntervalSince1970: 1_798_365_660)  // 10:01:00
    /// Each wait that began, also one that ended or was cancelled.
    private(set) var sleeps: [Double] = []
    private var sleepers: [Sleeper] = []

    /// The waits that `wake()` ends. A cancelled one is gone at once, also before its task ran again.
    var sleeping: [Double] { sleepers.filter { !$0.isCancelled }.map(\.seconds) }
    var isSleeping: Bool { !sleeping.isEmpty }

    var pace: ChatPace { ChatPace(now: { Self.start }, sleep: { [weak self] in try await self?.wait($0) }) }

    private final class Sleeper: @unchecked Sendable {
        let seconds: Double
        private let events: AsyncStream<Void>
        private let end: AsyncStream<Void>.Continuation
        private let lock = NSLock()
        private var cancelled = false

        init(_ seconds: Double) {
            self.seconds = seconds
            (events, end) = AsyncStream<Void>.makeStream()
        }

        var isCancelled: Bool { lock.withLock { cancelled } }

        func finish() { end.finish() }

        func wait() async throws {
            await withTaskCancellationHandler {
                for await _ in events {}
            } onCancel: {
                lock.withLock { cancelled = true }
            }
            try Task.checkCancellation()
        }
    }

    private func wait(_ seconds: Double) async throws {
        sleeps.append(seconds)
        let sleeper = Sleeper(seconds)
        // A task that was cancelled before never waits, so no test must see it.
        if !Task.isCancelled { sleepers.append(sleeper) }
        defer { sleepers.removeAll { $0 === sleeper } }
        try await sleeper.wait()
    }

    func wake() {
        sleepers.forEach { $0.finish() }
        sleepers = []
    }
}

/// Holds an answer back until the test lets it go.
@MainActor
final class ChatGate {
    private var waiting: [CheckedContinuation<Void, Never>] = []
    private var isOpen = false
    var isReached: Bool { !waiting.isEmpty }
    func pass() async { if !isOpen { await withCheckedContinuation { waiting.append($0) } } }
    func open() {
        isOpen = true
        waiting.forEach { $0.resume() }
        waiting = []
    }
}

@MainActor
func chatEventually(_ what: Comment, sourceLocation: SourceLocation = #_sourceLocation, _ check: () -> Bool) async {
    // Long, because a full suite on a busy machine can hold each test back for seconds.
    let end = ContinuousClock.now + .seconds(30)
    while ContinuousClock.now < end {
        if check() { return }
        try? await Task.sleep(for: .milliseconds(1))
    }
    Issue.record(what, sourceLocation: sourceLocation)
}

/// Gives work that must not happen the time to happen.
func chatSettle() async { try? await Task.sleep(for: .milliseconds(40)) }
