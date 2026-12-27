import Foundation

/// What a new turn sends. The server builds the history from the stored messages.
public struct ChatTurnRequest: Sendable, Equatable {
    public var message: String
    public var conversationID: String?
    /// The same id for each repeat of one message: the server then starts one turn only.
    public var clientTurnID: String
    /// Names the turn for a stop and for a message into it.
    public var steerKey: String
    public var model: String?
    public var reasoningEffort: String?
    public var trustMode: String
    public var allowedTools: Set<String>
    public var locale: String?
    public var timeZone: String?
    public var mediaIDs: [String]

    public init(
        message: String, conversationID: String?, clientTurnID: String = UUID().uuidString.lowercased(),
        steerKey: String = UUID().uuidString.lowercased(), model: String? = nil, reasoningEffort: String? = nil,
        trustMode: String = "supervised", allowedTools: Set<String> = [], locale: String? = nil,
        timeZone: String? = nil, mediaIDs: [String] = []
    ) {
        self.message = message
        self.conversationID = conversationID
        self.clientTurnID = clientTurnID
        self.steerKey = steerKey
        self.model = model
        self.reasoningEffort = reasoningEffort
        self.trustMode = trustMode
        self.allowedTools = allowedTools
        self.locale = locale
        self.timeZone = timeZone
        self.mediaIDs = mediaIDs
    }

    var json: ChatJSON {
        var fields: [String: ChatJSON] = [
            "user_message": .string(message), "client_turn_id": .string(clientTurnID), "steer_key": .string(steerKey),
            "trust_mode": .string(trustMode), "detach": .bool(true), "history": .string("stored"),
        ]
        fields["conversation_id"] = conversationID.map(ChatJSON.string)
        fields["model"] = model.map(ChatJSON.string)
        fields["reasoning_effort"] = reasoningEffort.map(ChatJSON.string)
        fields["locale"] = locale.map(ChatJSON.string)
        fields["timezone"] = timeZone.map(ChatJSON.string)
        if !allowedTools.isEmpty {
            fields["chat_allowed_tools"] = .array(allowedTools.sorted().map(ChatJSON.string))
        }
        if !mediaIDs.isEmpty { fields["media_ids"] = .array(mediaIDs.map(ChatJSON.string)) }
        return .object(fields)
    }
}

/// What a client of a turn gets. Handle each one before the next one.
public enum ChatUpdate: Sendable, Equatable {
    /// Apply the frame's event. Each event comes once.
    case frame(ChatFrame)
    /// The connection broke, and the client tries to join the turn again.
    case reconnecting(attempt: Int)
    /// The server has a new log of the turn. Load the stored chat and start the turn on it again: the
    /// turn's events now come from the first one.
    case restarted
    /// The server has no events of the turn any more. Load the stored chat. This is the last update.
    case gone
    /// Nobody could say how the turn ended. Load the stored chat later. This is the last update.
    case lost
}

/// The chat's calls to the server: send, follow a turn, stop, steer and approve.
public struct ChatClient: Sendable {
    /// Joins that fail one after another before the client gives up.
    static let maxAttempts = 6
    /// The response header with the id of the turn's log (SKY-1699).
    static let logHeader = "x-turn-log-id"

    private static let root = "/optimizations/generalist-agent"

    private let connection: any ChatConnection
    private let pause: @Sendable (Duration) async throws -> Void

    public init(
        connection: any ChatConnection,
        pause: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    ) {
        self.connection = connection
        self.pause = pause
    }

    /// Start a turn and follow it to its end, over as many connections as that takes.
    ///
    /// The end of the caller's task ends only the connection. The turn goes on; only `stop` ends it.
    /// A stopped turn has no last event, so the caller ends the loop itself after `stop`.
    public func send(_ turn: ChatTurnRequest) -> AsyncThrowingStream<ChatUpdate, any Error> {
        follow(start: turn, turnID: nil)
    }

    /// Join a turn that runs, from its first event.
    public func follow(turnID: String) -> AsyncThrowingStream<ChatUpdate, any Error> {
        follow(start: nil, turnID: turnID)
    }

    /// Stop the turn that runs under `steerKey`.
    public func stop(steerKey: String) async throws {
        _ = try await post(Self.root + "/stop", ["steer_key": .string(steerKey)])
    }

    /// Send a message into the running turn. The turn answers with a `steerApplied` event for the id.
    public func steer(_ text: String, steerKey: String) async throws -> String {
        let answer = try await post(
            "/optimizations/agent-steer", ["steer_key": .string(steerKey), "text": .string(text)])
        guard let id = answer["id"]?.string else { throw ChatFailure.unreadable }
        return id
    }

    /// Answer an approval. False means that nothing waited for the answer any more.
    public func approve(
        _ id: String, approved: Bool, forChat: Bool = false, note: String? = nil
    ) async throws -> Bool {
        var fields: [String: ChatJSON] = [
            "call_id": .string(id), "approved": .bool(approved),
            "scope": .string(approved && forChat ? "conversation" : "once"),
        ]
        fields["note"] = note.map(ChatJSON.string)
        let answer = try await post(Self.root + "/confirm", fields)
        guard let resolved = answer["resolved"]?.bool else { throw ChatFailure.unreadable }
        return resolved
    }

    private func post(_ path: String, _ fields: [String: ChatJSON]) async throws -> [String: ChatJSON] {
        let request = try Self.request(path, .object(fields))
        let response: ChatResponse
        do { response = try await connection.send(request) } catch { throw Self.failure(error) }
        guard (200..<300).contains(response.status) else {
            throw ChatFailure(status: response.status, body: response.body)
        }
        return (try? JSONDecoder().decode(ChatJSON.self, from: response.body))?.object ?? [:]
    }

    private static func request(_ path: String, _ body: ChatJSON) throws -> ChatRequest {
        let encoder = JSONEncoder()
        // A repeated send is the same request, byte for byte.
        encoder.outputFormatting = .sortedKeys
        return ChatRequest(
            method: "POST", path: path, headers: ["Content-Type": "application/json", "Accept": "text/event-stream"],
            body: try encoder.encode(body))
    }

    private static func failure(_ error: any Error) -> any Error {
        error is CancellationError || error is ChatFailure ? error : ChatFailure.unreachable
    }

    private func follow(start: ChatTurnRequest?, turnID: String?) -> AsyncThrowingStream<ChatUpdate, any Error> {
        AsyncThrowingStream { updates in
            let task = Task {
                do {
                    var follower = Follower(client: self, start: start, turnID: turnID, updates: updates)
                    try await follower.run()
                    updates.finish()
                } catch {
                    updates.finish(throwing: Self.failure(error))
                }
            }
            updates.onTermination = { _ in task.cancel() }
        }
    }

    /// Follows one turn over its connections.
    private struct Follower {
        let client: ChatClient
        let start: ChatTurnRequest?
        var turnID: String?
        let updates: AsyncThrowingStream<ChatUpdate, any Error>.Continuation

        private var lastID = 0
        private var logID: String?
        private var received = false
        private var ended = false
        private var failures = 0

        init(
            client: ChatClient, start: ChatTurnRequest?, turnID: String?,
            updates: AsyncThrowingStream<ChatUpdate, any Error>.Continuation
        ) {
            self.client = client
            self.start = start
            self.turnID = turnID
            self.updates = updates
        }

        mutating func run() async throws {
            while true {
                do {
                    if try await readConnection() || ended { return }
                } catch let failure as ChatFailure where failure != .unreachable {
                    throw failure
                } catch is CancellationError {
                    throw CancellationError()
                } catch {
                    // The connection broke. The turn can still run.
                }
                try Task.checkCancellation()
                failures += 1
                // Without a turn id and event ids, a rejoin would start a second turn or repeat text.
                let canJoin = !received || (turnID != nil && lastID > 0)
                guard canJoin, failures <= ChatClient.maxAttempts else {
                    if !ended { updates.yield(.lost) }
                    return
                }
                // After its end, the turn misses only the title and the final cost, so this needs no words.
                if !ended { updates.yield(.reconnecting(attempt: failures)) }
                try await client.pause(.milliseconds(500 << (failures - 1)))
            }
        }

        /// Read one connection to its end. True when nothing more can come.
        private mutating func readConnection() async throws -> Bool {
            let response = try await client.connection.open(try request())
            switch response.status {
            case 200..<300: break
            case 410:
                if !ended { updates.yield(.gone) }
                return true
            // The server or the way to it is down for a moment. A send may repeat too: its id starts one turn only.
            case 500...: return false
            default: throw ChatFailure(status: response.status, body: response.body)
            }
            if let log = response.headers[ChatClient.logHeader] {
                if let logID, logID != log {
                    self.logID = log
                    lastID = 0
                    failures += 1
                    guard failures <= ChatClient.maxAttempts else { return false }
                    updates.yield(.restarted)
                    // This answer can miss the first events of the new log, so the next one asks for all.
                    return try await readConnection()
                }
                logID = log
            }
            // The answer to a repeated send of a turn that ended is no stream (SKY-1714).
            if let id = (try? JSONDecoder().decode(ChatJSON.self, from: response.body))?.object?["turn_id"]?.string {
                turnID = id
                return false
            }
            for try await event in response.events {
                guard let frame = ChatFrame(id: event.id, event: event.name, data: event.data) else { continue }
                if let id = frame.id {
                    guard id > lastID else { continue }
                    lastID = id
                }
                failures = 0
                received = true
                switch frame.event {
                case let .conversationMeta(_, _, id, _): turnID = id ?? turnID
                case .done, .failure: ended = true
                default: break
                }
                updates.yield(.frame(frame))
            }
            return false
        }

        private func request() throws -> ChatRequest {
            if let turnID {
                let headers = ["Accept": "text/event-stream"].merging(
                    lastID > 0 ? ["Last-Event-ID": String(lastID)] : [:], uniquingKeysWith: { $1 })
                let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
                let id = turnID.addingPercentEncoding(withAllowedCharacters: allowed) ?? ""
                return ChatRequest(method: "GET", path: "\(ChatClient.root)/turns/\(id)/events", headers: headers)
            }
            guard let start else { throw ChatFailure.unreadable }
            return try ChatClient.request(ChatClient.root, start.json)
        }
    }
}
