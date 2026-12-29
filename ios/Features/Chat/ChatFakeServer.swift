#if DEVELOPMENT
import Foundation
import SkynetCore

/// The chat part of the server inside the app for the smoke test. `App/Development/FakeServer.swift` has no chats
/// and no streams. Only development builds have it.
///
/// It has one chat. Each message starts a turn that asks to run a command, and ends after the answer.
actor ChatFakeServer: ChatRequestSender, EventStreamConnection {
    static let command = "echo hello"
    static let answer = "The command ran."

    /// Nil when the app runs with the real server.
    static let launched = ProcessInfo.processInfo.arguments.contains("-fakeServer") ? ChatFakeServer() : nil

    #if DEBUG
    private let computer = ComputerFakeServer.make()
    #endif

    private var messages: [[String: Any]] = []
    private var turnID: String?
    /// The turn of each send, by its `client_turn_id`. A repeat starts no other one.
    private var turns: [String: String] = [:]
    private var log: [ServerSentEvent] = []
    private var streams: [EventStream.Continuation] = []

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        #if DEBUG
        if let computer, Self.isForComputer(request) {
            let answer = try await computer.send(request)
            // The person at the computer allows each phone at once.
            await computer.allow()
            return answer
        }
        #endif
        let chat = "/agent/conversations/chat"
        switch request.url?.path {
        case "/agent/conversations":
            let row = ["id": "chat", "title": "Test chat", "updated_at": "2026-12-27T10:00:00Z"]
            return try Self.json(messages.isEmpty ? [] : [row])
        case chat:
            return try Self.json([
                "id": "chat", "title": "Test chat", "messages": messages, "has_more": false,
                "updated_at": "\(messages.count)", "turn_id": turnID.map { $0 as Any } ?? NSNull(),
            ])
        case "/optimizations/generalist-agent/confirm":
            let approved = Self.fields(request)["approved"] as? Bool ?? false
            let isWaiting = turnID != nil
            if isWaiting { end(approved: approved) }
            return try Self.json(["resolved": isWaiting])
        default:
            return (404, Data())
        }
    }

    func open(_ request: URLRequest) async throws -> EventStream {
        #if DEBUG
        if let computer, Self.isForComputer(request) { return try await computer.open(request) }
        #endif
        if request.httpMethod == "POST" {
            let fields = Self.fields(request)
            let sendID = fields["client_turn_id"] as? String ?? ""
            if turns[sendID] == nil {
                start(fields["user_message"] as? String ?? "")
                turns[sendID] = turnID
            } else if let turn = turns[sendID], turn != turnID {
                let first = try Self.json(["conversation_id": "chat", "turn_id": turn, "state": "finished"])
                throw EventStreamError.contentType("application/json", body: first.body)
            }
        }
        let after = request.value(forHTTPHeaderField: "Last-Event-ID").flatMap(Int.init)
        let (events, stream) = EventStream.makeStream()
        if after == nil { stream.yield(.init(name: "turn_replay", data: #"{"last":\#(log.count)}"#)) }
        for event in log.dropFirst(after ?? 0) { stream.yield(event) }
        if turnID == nil { stream.finish() } else { streams.append(stream) }
        return events
    }

    private func start(_ text: String) {
        messages.append(["id": messages.count + 1, "role": "user", "content": text])
        // As on the server, a turn has the id of its message.
        let turn = "\(messages.count)"
        turnID = turn
        log = []
        emit(
            "conversation_meta",
            [
                "conversation_id": "chat", "title": "Test chat", "turn_id": turn, "user_message_id": messages.count,
            ])
        let call: [String: Any] = ["id": "call", "tool": "exec_command", "arguments": ["cmd": Self.command]]
        emit("tool_start", call)
        emit("pending_approval", call.merging(["chat_rule": true]) { $1 })
    }

    private func end(approved: Bool) {
        emit("approval_resolved", ["id": "call", "tool": "exec_command", "approved": approved])
        emit("tool_end", ["id": "call", "tool": "exec_command", "status": "ok", "result": "hello"])
        emit("done", ["assistant_message": Self.answer, "model": "test"])
        messages.append(["id": messages.count + 1, "role": "assistant", "content": Self.answer, "model": "test"])
        turnID = nil
        emit("turn_end", [:])
        streams.forEach { $0.finish() }
        streams = []
    }

    private func emit(_ name: String, _ fields: [String: Any]) {
        let data = (try? JSONSerialization.data(withJSONObject: fields)) ?? Data()
        let event = ServerSentEvent(
            name: name, data: String(decoding: data, as: UTF8.self), lastEventID: "\(log.count + 1)")
        log.append(event)
        streams.forEach { $0.yield(event) }
    }

    #if DEBUG
    private static func isForComputer(_ request: URLRequest) -> Bool {
        request.url?.path.hasPrefix("/remote-control/") == true
    }
    #endif

    private static func fields(_ request: URLRequest) -> [String: Any] {
        let body = request.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) }
        return body as? [String: Any] ?? [:]
    }

    private static func json(_ value: Any) throws -> (status: Int, body: Data) {
        (200, try JSONSerialization.data(withJSONObject: value))
    }
}
#endif
