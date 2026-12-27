import Foundation

@testable import SkynetCore

#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A server with one chat that takes messages. It runs, stores and charges a turn for each send that arrives.
@MainActor
final class FakeTurnServer: ChatRequestSender, EventStreamConnection {
    struct Lost: Error {}
    typealias Route = @MainActor ([String: ChatJSON]) async throws -> (Int, ChatJSON)

    /// What happens to the next send.
    enum Fault { case neverArrives, losesReply, status(Int) }

    var fault: Fault?
    /// The fault also hits each repeat of the send.
    var faultStays = false
    var isOnline = true
    var routes: [String: Route] = [:]
    /// Runs when a send arrives, before its answer.
    var beforeStream: @MainActor () async -> Void = {}

    var rows: [ChatJSON] = []
    /// Chats that the person has beside `c-1`: the list row and the first message.
    var otherChats: [(id: String, created: String, updated: String, text: String)] = []
    private(set) var turnID: String?
    private(set) var charges = 0
    private(set) var requests: [(path: String, body: [String: ChatJSON])] = []
    private(set) var uploads: [Data] = []
    private var turns: [String: String] = [:]
    /// The id of each send that did not arrive, by its text.
    private var late: [String: String] = [:]
    /// Nobody can follow the running turn, so a repeat of its send only names it.
    var hasNoLog = false
    private var log: [ServerSentEvent] = []
    private var streams: [EventStream.Continuation] = []

    static let root = "/optimizations/generalist-agent"
    static let steerPath = "/optimizations/agent-steer"

    /// Also the repeats of a send, which the client makes by itself.
    var sends: [[String: ChatJSON]] { bodies(Self.root) }
    /// The ids of the sends with this text. The server runs one turn for each.
    func ids(_ text: String) -> Set<String> {
        Set(sends.filter { $0.text("user_message") == text }.compactMap { $0.text("client_turn_id") })
    }
    func bodies(_ path: String) -> [[String: ChatJSON]] { requests.filter { $0.path == path }.map(\.body) }
    var userRows: [String] {
        rows.compactMap { $0.object?["role"] == .string("user") ? $0.object?["content"]?.string : nil }
    }

    func client() -> ChatClient {
        ChatClient(
            host: URL(string: "https://api.example.com")!, streams: self, sender: self,
            pause: { _ in })
    }

    func source(_ id: String) -> CloudChatSource {
        CloudChatSource(
            conversationID: id, history: ChatHistoryClient(host: URL(string: "https://api.example.com")!, sender: self),
            client: client())
    }

    // MARK: Turn

    func emit(_ name: String, _ data: ChatJSON) {
        let text = String(decoding: try! JSONEncoder().encode(data), as: UTF8.self)
        let event = ServerSentEvent(name: name, data: text, lastEventID: "\(log.count + 1)")
        log.append(event)
        streams.forEach { $0.yield(event) }
    }

    func emit(_ name: String, _ json: String) {
        emit(name, try! JSONDecoder().decode(ChatJSON.self, from: Data(json.utf8)))
    }

    /// End the turn with a stored answer. After a stop, `turn_end` comes alone.
    func finish(_ text: String = "Done.", tools: [ChatJSON] = [], isStop: Bool = false) {
        if !isStop { emit("done", .object(["assistant_message": .string(text), "model": .string("acme/large")])) }
        turnID = nil
        rows.append(
            FakeChatBackend.message(
                rows.count + 1, "assistant", text, ["tool_calls": .array(tools), "model": .string("acme/large")]))
        emit("turn_end", "{}")
        streams.forEach { $0.finish() }
        streams = []
    }

    /// A turn that another device starts.
    func startElsewhere(_ text: String) {
        begin(text)
    }

    /// A send that seemed lost arrives now.
    func arriveLate(_ text: String) {
        begin(text)
        turns[late[text]!] = turnID!
    }

    private func begin(_ text: String) {
        charges += 1
        rows.append(FakeChatBackend.message(rows.count + 1, "user", text))
        // As on the server, a turn has the id of its message.
        turnID = "\(rows.count)"
        log = []
        emit(
            "conversation_meta",
            .object([
                "conversation_id": .string("c-1"), "title": .string("Chat"), "turn_id": .string(turnID!),
                "user_message_id": .integer(Int64(rows.count)),
            ]))
    }

    // MARK: Requests

    nonisolated func open(_ request: URLRequest) async throws -> EventStream { try await openStream(request) }

    private func openStream(_ request: URLRequest) async throws -> EventStream {
        let path = request.url!.path
        guard isOnline else { throw Lost() }
        let body = try request.httpBody.map { try JSONDecoder().decode(ChatJSON.self, from: $0) }?.object ?? [:]
        requests.append((path, body))
        if let route = routes[path] {
            let (status, events) = try await route(body)
            guard status == 200 else { throw EventStreamError.status(status) }
            return EventStream { stream in
                for event in events.array ?? [] {
                    let data = String(decoding: try! JSONEncoder().encode(event.object!["data"]!), as: UTF8.self)
                    stream.yield(
                        ServerSentEvent(name: event.object!["event"]!.string!, data: data, lastEventID: ""))
                }
                stream.finish()
            }
        }
        guard path == Self.root else { return follow(request.value(forHTTPHeaderField: "Last-Event-ID")) }
        let fault = fault
        if !faultStays { self.fault = nil }
        if case .neverArrives = fault {
            late[body["user_message"]!.string!] = body["client_turn_id"]!.string!
            throw Lost()
        }
        if case let .status(status) = fault { throw EventStreamError.status(status) }
        let key = body["client_turn_id"]!.string!
        // The server runs one turn for one id in one chat, and a repeat costs nothing.
        if turns[key] == nil {
            begin(body["user_message"]!.string!)
            turns[key] = turnID!
        } else if turns[key] != turnID || hasNoLog {
            throw EventStreamError.contentType("application/json")
        }
        await beforeStream()
        if case .losesReply = fault { throw Lost() }
        return follow(nil)
    }

    private func follow(_ after: String?) -> EventStream {
        let (events, stream) = EventStream.makeStream()
        if after == nil { stream.yield(.init(name: "turn_replay", data: #"{"last":\#(log.count)}"#)) }
        for event in log.dropFirst(after.flatMap(Int.init) ?? 0) { stream.yield(event) }
        if turnID == nil { stream.finish() } else { streams.append(stream) }
        return events
    }

    nonisolated func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        let (status, body) = try await answer(request)
        return (status, body == .null ? Data() : try JSONEncoder().encode(body))
    }

    private func answer(_ request: URLRequest) async throws -> (Int, ChatJSON) {
        let path = request.url!.path
        let isUpload = request.value(forHTTPHeaderField: "Content-Type")?.hasPrefix("multipart/") == true
        if isUpload { uploads.append(request.httpBody!) }
        let json = isUpload ? nil : request.httpBody
        let body = try json.map { try JSONDecoder().decode(ChatJSON.self, from: $0) }?.object ?? [:]
        requests.append((request.httpMethod == "DELETE" ? "DELETE \(path)" : path, body))
        guard isOnline else { throw Lost() }
        if let route = routes[path] { return try await route(body) }
        if request.httpMethod == "DELETE" { return (204, .null) }
        if path == Self.root, let turn = body["client_turn_id"]?.string.flatMap({ turns[$0] }) {
            return (
                200,
                .object([
                    "conversation_id": .string("c-1"), "turn_id": .string(turn),
                    "state": .string(turn == turnID ? "running" : "finished"),
                ])
            )
        }
        if path == "/agent/conversations" { return (200, .array(list())) }
        if let other = otherChats.first(where: { path == "/agent/conversations/\($0.id)" }) {
            let message = FakeChatBackend.message(900, "user", other.text)
            return (200, .object(["id": .string(other.id), "messages": .array([message])]))
        }
        guard path == "/agent/conversations/c-1" else { return (404, .object(["code": .string("x")])) }
        return (
            200,
            .object([
                "id": .string("c-1"), "title": .string("Chat"), "updated_at": .string("v\(rows.count)"),
                "messages": .array(rows), "has_more": .bool(false), "turn_id": turnID.map(ChatJSON.string) ?? .null,
            ])
        )
    }
}

extension FakeTurnServer {
    private func list() -> [ChatJSON] {
        let own = rows.isEmpty ? [] : [("c-1", "2026-12-27T10:05:00Z", "2026-12-27T10:05:00Z")]
        return (own + otherChats.map { ($0.id, $0.created, $0.updated) }).map { id, created, updated in
            .object(["id": .string(id), "created_at": .string(created), "updated_at": .string(updated)])
        }
    }
}

extension Dictionary where Key == String, Value == ChatJSON {
    func text(_ name: String) -> String? { self[name]?.string }
}
