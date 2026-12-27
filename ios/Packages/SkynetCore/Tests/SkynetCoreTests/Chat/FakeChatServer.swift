import Foundation

@testable import SkynetCore

/// A server with one turn and its log of events. It answers without a network.
actor FakeChatServer: ChatConnection {
    struct Broken: Error {}

    private(set) var requests: [ChatRequest] = []
    private var log: [ChatStreamResponse.Event]
    private var logID: String
    /// How many events the next connections send before they break; after them, a connection sends all.
    private var cuts: [Int]
    /// A rejoin sends this many events that the client has already.
    private let repeats: Int
    private var statuses: [Int] = []
    private var answers: [String: ChatResponse] = [:]
    private var onRejoin: (@Sendable (isolated FakeChatServer) -> Void)?

    init(_ log: [ChatStreamResponse.Event], cuts: [Int] = [], repeats: Int = 0, logID: String = "log-1") {
        self.log = log
        self.cuts = cuts
        self.repeats = repeats
        self.logID = logID
    }

    func answer(_ path: String, _ response: ChatResponse) { answers[path] = response }
    func refuse(_ statuses: [Int]) { self.statuses = statuses }
    func beforeRejoin(_ change: @escaping @Sendable (isolated FakeChatServer) -> Void) { onRejoin = change }
    func restart(_ log: [ChatStreamResponse.Event], logID: String) { (self.log, self.logID) = (log, logID) }

    func send(_ request: ChatRequest) async throws -> ChatResponse {
        requests.append(request)
        guard let answer = answers[request.path] else { throw Broken() }
        return answer
    }

    func open(_ request: ChatRequest) async throws -> ChatStreamResponse {
        requests.append(request)
        if requests.count > 1, let change = onRejoin {
            onRejoin = nil
            change(self)
        }
        if !statuses.isEmpty {
            let status = statuses.removeFirst()
            if status != 200 { return ChatStreamResponse(status: status, body: Data(#"{"code":"some.code"}"#.utf8)) }
        }
        let after = request.headers["Last-Event-ID"].flatMap { Int($0) } ?? 0
        let start = log.firstIndex { ($0.id.flatMap { Int($0) } ?? .max) > after } ?? log.count
        let events = log[(after == 0 ? 0 : max(0, start - repeats))...]
        let cut = cuts.isEmpty ? nil : cuts.removeFirst()
        return ChatStreamResponse(
            status: 200, headers: [ChatClient.logHeader: logID],
            events: AsyncThrowingStream { stream in
                for event in events.prefix(cut ?? events.count) { stream.yield(event) }
                stream.finish(throwing: cut == nil ? nil : Broken())
            })
    }
}
