import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// What a new turn sends. The server builds the history from the stored messages.
public struct ChatTurnRequest: Sendable, Equatable {
    public var message: String
    public var conversationID: String?
    /// The same id for each repeat of one message: the server then starts one turn only. It has 16 to 64 of the
    /// characters A-Z a-z 0-9 _ and -.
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
    /// The card in the text of each stored document, by the document's id.
    public var mediaCards: [String: String]
    /// The parts of the message that the person did not write, in code points.
    public var modelParts: [ChatWrittenText.Part]
    /// The newest stored message on the screen. The server refuses a send that did not see a scheduled turn.
    public var seenMessageID: Int?
    /// Where a new chat works. The server reads it only when the turn makes the chat.
    public var place: ChatPlace
    /// Put this turn in the place of the chat's last one, when that one has the same message.
    public var replacesLast: Bool
    /// What the setup of a run holds now, for the agent of a setup chat. Nil in each other chat.
    public var wizardState: [String: ChatJSON]?

    public init(
        message: String, conversationID: String?, clientTurnID: String = UUID().uuidString.lowercased(),
        steerKey: String = UUID().uuidString.lowercased(), model: String? = nil, reasoningEffort: String? = nil,
        trustMode: String = "supervised", allowedTools: Set<String> = [], locale: String? = nil,
        timeZone: String? = nil, mediaIDs: [String] = [], mediaCards: [String: String] = [:],
        modelParts: [ChatWrittenText.Part] = [], seenMessageID: Int? = nil, place: ChatPlace = ChatPlace(),
        replacesLast: Bool = false, wizardState: [String: ChatJSON]? = nil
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
        self.mediaCards = mediaCards
        self.modelParts = modelParts
        self.seenMessageID = seenMessageID
        self.place = place
        self.replacesLast = replacesLast
        self.wizardState = wizardState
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
        if !mediaCards.isEmpty { fields["media_cards"] = .object(mediaCards.mapValues(ChatJSON.string)) }
        if !modelParts.isEmpty { fields["model_parts"] = .array(modelParts.map(\.json)) }
        fields["seen_message_id"] = seenMessageID.map { .integer(Int64($0)) }
        fields["wizard_state"] = wizardState.map(ChatJSON.object)
        if replacesLast { fields["regenerate"] = .bool(true) }
        if conversationID == nil { fields.merge(place.fields) { $1 } }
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
    /// The server has no events of the turn any more, or the turn ended with no reply event because somebody
    /// stopped it. Load the stored chat. When it still names the turn, `follow` it one time more from its start.
    /// This is the last update.
    case gone
    /// The server had this send already, and it started no second turn. Load the stored chat, and do not send the
    /// message again. This is the last update.
    case alreadySent(ChatSentTurn)
    /// Nobody could say how the turn ended. Load the stored chat later. This is the last update.
    case lost
}

/// The turn that an earlier send with the same `clientTurnID` started, when nobody can follow it.
public struct ChatSentTurn: Sendable, Equatable {
    public var conversationID: String
    public var turnID: String
    /// Whether the stored chat holds the reply. Else the turn still runs, and the chat has to load again later.
    public var isFinished: Bool

    public init(conversationID: String, turnID: String, isFinished: Bool) {
        self.conversationID = conversationID
        self.turnID = turnID
        self.isFinished = isFinished
    }
}

/// The chat's calls to the server: send, follow a turn, stop, steer and approve.
///
/// `streams` and `sender` add the access token to each request.
public struct ChatClient: Sendable {
    /// Joins that fail one after another before the client gives up.
    static let maxAttempts = 6

    static let root = "/optimizations/generalist-agent"

    private let host: URL
    let streams: any EventStreamConnection
    private let sender: any ChatRequestSender
    private let pause: @Sendable (Duration) async throws -> Void

    public init(
        host: URL, streams: any EventStreamConnection, sender: any ChatRequestSender,
        pause: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    ) {
        self.host = host
        self.streams = streams
        self.sender = sender
        self.pause = pause
    }

    /// Start a turn and follow it to its end, over as many connections as that takes.
    ///
    /// The end of the caller's task ends only the connection. The turn goes on; only `stop` ends it.
    /// After `stop`, the updates end by themselves when the server saved the part that it has. A caller that leaves
    /// earlier cancels its task, or keeps no reference to the stream: a stream that is still held stays connected.
    public func send(_ turn: ChatTurnRequest) -> AsyncThrowingStream<ChatUpdate, any Error> {
        follow(start: turn, turnID: nil)
    }

    /// Join a turn that runs, from its first event or after the `place` of a frame. `replayUntil` is that frame's.
    public func follow(
        turnID: String, after place: String? = nil, replayUntil: Int = 0
    ) -> AsyncThrowingStream<ChatUpdate, any Error> {
        follow(start: nil, turnID: turnID, after: place, replayUntil: replayUntil)
    }

    /// The steer key of a person's own turn that this device did not start, or whose key it lost.
    public static func steerKey(ofTurn turnID: String) -> String { "turn:\(turnID)" }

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

    /// Answer an approval. When nothing waits for the answer any more, the server refuses it with 404 or gives false.
    ///
    /// Not public: only the card of an open chat answers, never a notification or a swipe in a list.
    func approve(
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

    func post(_ path: String, _ fields: [String: ChatJSON]) async throws -> [String: ChatJSON] {
        try await answer(try request(path, body: .object(fields)))
    }

    /// The JSON object of a short answer; empty when the answer has none.
    func answer(_ request: URLRequest) async throws -> [String: ChatJSON] {
        let answer: (status: Int, body: Data)
        do { answer = try await sender.send(request) } catch { throw Self.failure(error) }
        guard (200..<300).contains(answer.status) else {
            throw ChatFailure(status: answer.status, body: answer.body)
        }
        return (try? JSONDecoder().decode(ChatJSON.self, from: answer.body))?.object ?? [:]
    }

    /// Which turn a repeated send found.
    private static func sentTurn(_ body: Data) throws -> ChatSentTurn {
        let object = (try? JSONDecoder().decode(ChatJSON.self, from: body))?.object
        guard let conversationID = object?["conversation_id"]?.string, let turnID = object?["turn_id"]?.string,
            let state = object?["state"]?.string
        else { throw ChatFailure.unreadable }
        return ChatSentTurn(conversationID: conversationID, turnID: turnID, isFinished: state == "finished")
    }

    func request(_ path: String, body: ChatJSON? = nil) throws -> URLRequest {
        var request = URLRequest(url: host.appending(path: path))
        guard let body else { return request }
        let encoder = JSONEncoder()
        // A repeated send is the same request, byte for byte.
        encoder.outputFormatting = .sortedKeys
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try encoder.encode(body)
        return request
    }

    static func failure(_ error: any Error) -> any Error {
        error is CancellationError || error is ChatFailure ? error : ChatFailure.unreachable
    }

    private func follow(
        start: ChatTurnRequest?, turnID: String?, after place: String? = nil, replayUntil: Int = 0
    ) -> AsyncThrowingStream<ChatUpdate, any Error> {
        AsyncThrowingStream { updates in
            let task = Task {
                do {
                    var follower = Follower(
                        client: self, start: start, turnID: turnID, after: place, replayUntil: replayUntil,
                        updates: updates)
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

        /// The newest event's id, as the server wrote it.
        private var lastID: String?
        private var log: String?
        private var received = false
        private var ended = false
        private var failures = 0
        /// The number of the newest event when this client joined from the turn's start.
        private var replayUntil = 0

        init(
            client: ChatClient, start: ChatTurnRequest?, turnID: String?, after place: String?, replayUntil: Int,
            updates: AsyncThrowingStream<ChatUpdate, any Error>.Continuation
        ) {
            self.client = client
            self.start = start
            self.turnID = turnID
            self.updates = updates
            guard let place, let known = Place(place) else { return }
            (lastID, log, self.replayUntil) = (place, known.log, replayUntil)
        }

        mutating func run() async throws {
            while true {
                do {
                    switch try await readConnection() {
                    case .finished: return
                    // A turn that can be joined has a last event, so its stream closed too early.
                    case .closed: if ended && turnID == nil { return }
                    case .newLog:
                        (log, lastID, ended, replayUntil) = (nil, nil, false, 0)
                        failures += 1
                        guard failures <= ChatClient.maxAttempts else {
                            updates.yield(.lost)
                            return
                        }
                        updates.yield(.restarted)
                        // That answer can miss the first events of the new log, so the next one asks for all.
                        continue
                    }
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
                let canJoin = !received || (turnID != nil && lastID != nil)
                guard canJoin, failures <= ChatClient.maxAttempts else {
                    if !ended { updates.yield(.lost) }
                    return
                }
                // After its end, the turn misses only the title and the final cost, so this needs no words.
                if !ended { updates.yield(.reconnecting(attempt: failures)) }
                try await client.pause(.milliseconds(500 << (failures - 1)))
            }
        }

        private enum End {
            /// Nothing more can come.
            case finished
            case closed
            /// The server has a new log of the turn.
            case newLog
        }

        /// Read one connection. Its request ends when this returns, so only one is open at a time.
        private mutating func readConnection() async throws -> End {
            let stream: EventStream
            // The answer to a send that repeats also starts at the first event, but nobody saw that one here.
            let isJoin = turnID != nil
            do {
                stream = try await client.streams.open(try request())
            } catch EventStreamError.status(410, _) {
                if !ended { updates.yield(.gone) }
                return .finished
            } catch let EventStreamError.status(status, code)
                where status < 500 || (code != nil && !isJoin && failures == 0)
            {
                // The server names an error of a send only when no turn runs. After a try that broke, the first one
                // can have started the turn: the server checks the sign-in before it looks for that turn.
                throw ChatFailure.refused(status: status, code: code)
            } catch let EventStreamError.contentType(_, body) {
                guard !isJoin else { throw ChatFailure.unreadable }
                updates.yield(.alreadySent(try ChatClient.sentTurn(body)))
                return .finished
            }
            var previous: (id: String, isNew: Bool)?
            for try await event in stream {
                let place = Place(event.lastEventID)
                if let place, place.log != log {
                    if log == nil || lastID == nil {
                        log = place.log
                    } else {
                        return .newLog
                    }
                }
                // The parser repeats the last id for an event that has none. Such an event goes with the one before it.
                let isNew =
                    if let previous, previous.id == event.lastEventID {
                        previous.isNew
                    } else if let place, let last = lastID.flatMap(Place.init) {
                        place.number > last.number
                    } else {
                        true
                    }
                previous = (event.lastEventID, isNew)
                guard isNew else { continue }
                if place != nil { lastID = event.lastEventID }
                guard var frame = ChatFrame(id: place?.number, event: event.name, data: event.data) else { continue }
                if case let .turnReplay(last) = frame.event {
                    // It is no event of the turn, so it proves nothing about a later join.
                    if isJoin, lastID == nil { replayUntil = last }
                    continue
                }
                if let number = place?.number { frame.isReplay = number <= replayUntil }
                frame.replayUntil = replayUntil
                // An event with no number can come again with each join, so it is no progress.
                if place != nil {
                    frame.place = event.lastEventID
                    failures = 0
                }
                received = true
                switch frame.event {
                case let .conversationMeta(_, _, id, _): turnID = id ?? turnID
                case .done, .failure: ended = true
                default: break
                }
                updates.yield(.frame(frame))
                if frame.event == .turnEnd {
                    if !ended { updates.yield(.gone) }
                    return .finished
                }
            }
            return .closed
        }

        private func request() throws -> URLRequest {
            guard let turnID else {
                guard let start else { throw ChatFailure.unreadable }
                return try client.request(ChatClient.root, body: start.json)
            }
            var request = try client.request("\(ChatClient.root)/turns/\(turnID)/events")
            if let lastID { request.setValue(lastID, forHTTPHeaderField: "Last-Event-ID") }
            return request
        }
    }

    /// The place of an event: `<number>`, or `<log id>:<number>`. The number increases in one log.
    private struct Place {
        var log: String
        var number: Int

        init?(_ id: String) {
            let parts = id.split(separator: ":", omittingEmptySubsequences: false)
            guard let number = parts.last.flatMap({ Int($0) }) else { return nil }
            self.number = number
            log = parts.dropLast().joined(separator: ":")
        }
    }
}
