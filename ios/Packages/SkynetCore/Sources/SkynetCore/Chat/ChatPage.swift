import Foundation

/// A part of a stored chat, in the same form that a live turn gives.
public struct ChatPage: Sendable, Equatable {
    public var id: String
    public var title: String
    /// Changes with each change of the chat.
    public var version: String?
    /// The turn that runs now. Its reply is not stored yet.
    public var turnID: String?
    /// Oldest first.
    public var messages: [ChatMessage]
    /// Whether older messages exist.
    public var hasMore: Bool
    /// The messages from the one with this id on can still change, because a turn or a subagent works.
    public var openFrom: Int?
    /// The pick on a key of the newest answer, when this person sent that turn. The model of a message can name the
    /// key of another person.
    var ownKeyModel: String?

    public init(
        id: String, title: String = "", version: String? = nil, turnID: String? = nil, messages: [ChatMessage] = [],
        hasMore: Bool = false, openFrom: Int? = nil
    ) {
        self.id = id
        self.title = title
        self.version = version
        self.turnID = turnID
        self.messages = messages
        self.hasMore = hasMore
        self.openFrom = openFrom
    }

    /// Read the answer of `GET /agent/conversations/{id}`.
    init?(_ json: ChatJSON) {
        guard let object = json.object, let id = object["id"]?.string, let rows = object["messages"]?.array else {
            return nil
        }
        self.init(
            id: id, title: object["title"]?.string ?? "", version: object["updated_at"]?.string,
            turnID: object["turn_id"]?.string, messages: Self.messages(rows),
            hasMore: object["has_more"]?.bool ?? false, openFrom: object["open_from"]?.int)
        ownKeyModel = object["own_key_model"]?.string
    }

    /// The server keeps the start of the sandbox on the user's message, because no reply is stored while it
    /// runs or after it fails. The chat shows it on the reply, so a turn without one gets an empty reply.
    static func messages(_ rows: [ChatJSON]) -> [ChatMessage] {
        var messages: [ChatMessage] = []
        var steps: [ChatStartStep] = []
        func addReplyForSteps() {
            guard !steps.isEmpty else { return }
            var reply = ChatMessage(role: .assistant, text: "")
            reply.startSteps = steps
            messages.append(reply)
            steps = []
        }
        for object in rows.compactMap(\.object) {
            var fields = ChatFields(object)
            var message = ChatMessage(stored: &fields)
            if message.role == .assistant {
                (message.startSteps, steps) = (steps, [])
            } else {
                addReplyForSteps()
                steps = fields.list("start_steps", ChatStartStep.init) ?? []
            }
            messages.append(message)
        }
        addReplyForSteps()
        return messages
    }
}

extension ChatMessage {
    /// Read one stored message. Every field is optional, so that a newer server breaks nothing.
    init(stored fields: inout ChatFields) {
        self.init(
            role: fields.string("role") == "assistant" ? .assistant : .user, text: fields.string("content") ?? "",
            id: fields.int("id"))
        createdAt = fields.json("created_at")?.date
        isSteer = fields.flag("steer")
        sideCents = max(0, fields.double("side_cents") ?? 0)
        model = fields.text("model")
        servedModel = fields.text("served_model")
        stats = fields.json("stats")?.object.map(ChatStats.init)
        plan = fields.text("plan")
        if role == .user {
            media = fields.list("media", ChatToolMedia.init) ?? []
            modelParts = (fields.json("model_parts")?.array ?? []).compactMap(ChatWrittenText.Part.init)
        }
        tools = fields.list("tool_calls", ChatToolCall.init(stored:)) ?? []
        compaction = Self.compaction(fields.json("compaction")?.object)
        thinking = fields.list("thinking") { part in
            guard let text = part.text("reasoning") else { return nil }
            return Part(text: text, afterTools: part.int("toolsBefore") ?? 0, summary: part.text("summary"))
        } ?? []
        // The server counts only the agent's own calls here, but a message also holds the calls of subagents.
        let own = tools.indices.filter { tools[$0].parentID == nil }
        for index in thinking.indices {
            let count = min(thinking[index].afterTools, own.count)
            thinking[index].afterTools = count > 0 ? own[count - 1] + 1 : 0
        }
        narration = fields.list("narration") { part in
            guard let text = part.text("text"), let place = part.int("toolsBefore"), place >= 0 else { return nil }
            return Part(text: text, afterTools: place)
        } ?? []
        // An old message has the text with no places.
        if narration.isEmpty, let text = fields.text("commentary") { narration = [Part(text: text, afterTools: 0)] }
        // As in a live turn, a notice with no text and no words of the app stays out.
        notices = (fields.list("notices", ChatNotice.init) ?? [])
            .filter { !$0.message.isEmpty || $0.textKey != nil }
        if var list = fields.json("todos")?.object.map(ChatFields.init),
            let steps = list.list("steps", ChatTodoStep.init)
        {
            todos = Todos(
                explanation: list.string("explanation") ?? "", steps: steps, cutShort: list.flag("cut_short"))
        }
    }

    private static func compaction(_ object: [String: ChatJSON]?) -> ChatCompaction? {
        guard let object, let summary = object["summary"]?.string, !summary.isEmpty else { return nil }
        return ChatCompaction(
            summary: summary, reason: object["reason"]?.string ?? "",
            summarizedTurns: object["summarized_turns"]?.int ?? 0, tokensBefore: object["tokens_before"]?.int ?? 0,
            tokensAfter: object["tokens_after"]?.int ?? 0, cents: object["cents"]?.double)
    }
}

extension ChatToolCall {
    /// Read a stored call. Its details lie in `payload`, with names of the web app.
    init?(stored fields: inout ChatFields) {
        guard let id = fields.text("id"), let tool = fields.string("tool") else { return nil }
        var payload = ChatFields(fields.json("payload")?.object ?? [:])
        let stopped = payload.flag("stopped")
        // As on the web: a stored call is over, whatever its status says.
        self.init(id: id, tool: tool, status: fields.string("status") == "error" ? .error : stopped ? .stopped : .done)
        reason = fields.string("reason") ?? ""
        kind = payload.text("kind")
        parentID = payload.text("parentId")
        arguments = payload.json("arguments")?.object ?? [:]
        result = payload.json("result") ?? .null
        changes = payload.list("changes") { entry in
            let oldPath = entry.text("oldPath")
            var change = ChatFileChange(&entry)
            change?.oldPath = oldPath
            return change
        } ?? []
        exitCode = payload.int("exitCode")
        media = payload.list("media", ChatToolMedia.init) ?? []
        outcome = payload.json("outcome")?.object ?? [:]
        startFailure = payload.text("startFailure")
        canStop = payload.bool("stoppable")
        isWaiting = payload.flag("waiting")
        background = payload.flag("background")
        if let end = payload.text("backgroundEnd") {
            backgroundEnd = ChatBackgroundEnd(
                end: end, reason: payload.text("backgroundReason"), exitCode: payload.int("backgroundExitCode"),
                output: payload.text("backgroundOutput"),
                endedAt: payload.double("backgroundEndedAt").map { Date(timeIntervalSince1970: $0 / 1000) })
        }
        transcript = payload.list("transcript") { part in
            guard let text = part.text("text") else { return nil }
            return TranscriptPart(
                kind: part.string("kind") == "thinking" ? .thinking : .text, text: text,
                afterTools: part.int("tools") ?? 0)
        } ?? []
    }
}
