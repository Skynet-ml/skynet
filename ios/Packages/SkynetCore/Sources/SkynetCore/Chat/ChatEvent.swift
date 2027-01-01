import Foundation

/// One event of the chat stream, as `contracts/chat-stream/schema.json` describes it.
public enum ChatEvent: Sendable, Equatable {
    case conversationMeta(id: String, title: String, turnID: String?, userMessageID: Int?)
    case conversationTitle(conversationID: String, title: String, cutTitle: String)
    case toolNames([String])
    case mediaNotice(referenceIDs: [String])
    case startSteps([ChatStartStep])
    case messagePatch(ChatTextPatch, commentary: Bool)
    case messageReset
    case reasoningPatch(ChatTextPatch)
    case thinkingSummary(index: Int, text: String)
    case plan(String)
    case todoUpdate(explanation: String, steps: [ChatTodoStep])
    case toolPending(index: Int, tool: String)
    case toolArgumentsPatch(index: Int, chunk: String)
    case toolPendingClear
    case toolStart(ChatToolStart)
    case toolOutput(id: String, chunk: String, skipped: Bool)
    case toolEnd(ChatToolEnd)
    case backgroundEnd(id: String, end: ChatBackgroundEnd, report: String?)
    case subagentWaiting(id: String, waiting: Bool)
    case pendingApproval(ChatApproval)
    case approvalResolved(
        id: String, tool: String, approved: Bool, forChat: Bool, autoReviewDenied: Bool, expired: Bool)
    case approvalExpired(id: String)
    case inputRequest(ChatInputRequest)
    case inputResolved(requestID: String, expired: Bool)
    case inputUndelivered(questions: [ChatQuestion], answers: [String: [String]])
    case steerApplied(ids: [String], text: String, messageID: Int?)
    case contextUsage(ChatContextUsage, live: Bool)
    case compactionStart(reason: String, summarizedTurns: Int?)
    case compaction(ChatCompaction, keptTurns: Int)
    /// A command line agent condensed its own context, so the chat has no summary to keep.
    case cliCompaction
    case compactionError(cents: Double?)
    case notice(ChatNotice)
    case suggestions([String])
    case goal(ChatGoal)
    case done(ChatDone)
    case turnStats(ChatStats)
    case turnBilled
    case failure(code: String?, message: String?, parameters: [String: ChatJSON])
    /// The first frame of a join from the turn's start. `ChatFrame.isReplay` tells which frames are old.
    case turnReplay(last: Int)
    /// The last event of a turn that goes on without its client. The reply is saved and charged.
    case turnEnd
    /// An event of a newer server, or one without a field that it must have.
    case unknown(name: String, data: [String: ChatJSON])
}

/// One event with its place in the turn.
public struct ChatFrame: Sendable, Equatable {
    /// The event's number in the turn; nil when the server sent none.
    public var id: Int?
    /// The event's id as the server wrote it, to go on after it with `ChatClient.follow(turnID:after:)`.
    public var place: String?
    public var event: ChatEvent
    /// The fields of a known event that this version does not know.
    public var unknownFields: [String: ChatJSON]
    /// The event is older than this client's join of the turn. Show it, but do not act on it again: an approval can
    /// have its answer already, and a notice was given.
    public var isReplay = false
    /// The number of the last old event. A client that follows on after `place` needs it too.
    public var replayUntil = 0

    /// Read one server-sent event; nil when its data is no JSON object.
    public init?(id: Int?, event name: String, data: String) {
        guard case let .object(object)? = try? JSONDecoder().decode(ChatJSON.self, from: Data(data.utf8)) else {
            return nil
        }
        self.id = id
        var fields = ChatFields(object)
        if let known = ChatEvent(name: name, fields: &fields) {
            event = known
            unknownFields = fields.rest
        } else {
            event = .unknown(name: name, data: object)
            unknownFields = [:]
        }
    }
}

/// More text, which can replace the end of the earlier text.
public struct ChatTextPatch: Sendable, Equatable {
    public var chunk: String
    /// How many UTF-16 units of the earlier text the chunk replaces.
    public var replace: Int
    /// The call of the subagent or the script that wrote it; nil for the chat's own agent.
    public var parentID: String?

    public init(chunk: String, replace: Int = 0, parentID: String? = nil) {
        self.chunk = chunk
        self.replace = replace
        self.parentID = parentID
    }

    init?(_ fields: inout ChatFields) {
        guard let chunk = fields.string("chunk") else { return nil }
        self.init(chunk: chunk, replace: max(0, fields.int("replace") ?? 0), parentID: fields.text("parent_id"))
    }
}

public struct ChatToolStart: Sendable, Equatable {
    public var id: String
    public var tool: String
    public var reason: String
    public var arguments: [String: ChatJSON]
    public var kind: String?
    public var parentID: String?
    /// Whether a stop can reach this call alone; nil when the server did not say.
    public var canStop: Bool?

    init?(_ fields: inout ChatFields) {
        guard let id = fields.string("id"), let tool = fields.string("tool"),
            let arguments = fields.json("arguments")?.object
        else { return nil }
        self.id = id
        self.tool = tool
        self.arguments = arguments
        reason = fields.string("reason") ?? ""
        kind = fields.text("kind")
        parentID = fields.text("parent_id")
        canStop = fields.bool("stoppable")
        // Notes that the server keeps with the stored call.
        for name in ["native", "uncollected", "not_started"] { _ = fields.json(name) }
    }
}

public struct ChatToolEnd: Sendable, Equatable {
    public enum Status: String, Sendable {
        case ok, error, stopped
    }

    public var id: String
    public var tool: String
    public var status: Status
    public var result: ChatJSON
    public var changes: [ChatFileChange]
    public var exitCode: Int?
    public var media: [ChatToolMedia]
    /// The call started work that goes on after the call.
    public var background: Bool
    public var canStop: Bool?
    /// What a script printed and how it ended.
    public var outcome: [String: ChatJSON]
    /// Why a model that the user tagged did not start.
    public var startFailure: String?

    init?(_ fields: inout ChatFields) {
        guard let id = fields.string("id"), let tool = fields.string("tool"), let status = fields.string("status"),
            let result = fields.json("result")
        else { return nil }
        self.id = id
        self.tool = tool
        self.result = result
        // As on the web: a status that this version does not know is no success.
        self.status = Status(rawValue: status) ?? .error
        changes = fields.list("changes", ChatFileChange.init) ?? []
        exitCode = fields.int("exit_code")
        media = fields.list("media", ChatToolMedia.init) ?? []
        background = fields.flag("background")
        canStop = fields.bool("stoppable")
        outcome = fields.json("outcome")?.object ?? [:]
        startFailure = fields.text("startFailure")
        _ = fields.json("parent_id")
        // Whether the tool is Skynet's own. Only the web app uses it.
        _ = fields.json("own")
    }
}

public struct ChatFileChange: Sendable, Equatable {
    public var path: String
    public var change: String
    public var diff: String
    public var oldPath: String?

    init?(_ fields: inout ChatFields) {
        guard let path = fields.text("path") else { return nil }
        self.path = path
        change = fields.string("change") ?? "modify"
        diff = fields.string("diff") ?? ""
        oldPath = fields.text("old_path")
    }
}

/// A stored image of a tool call, or why there is none.
public struct ChatToolMedia: Sendable, Equatable {
    public var id: String?
    public var name: String?
    public var kind: String
    public var width: Int?
    public var height: Int?
    public var problem: String?
    /// The card of a document in the message's text.
    var card: String?

    /// A document that the server did not store: only the text of its message names it.
    init(documentName: String) {
        (name, kind) = (documentName, "document")
    }

    init?(_ fields: inout ChatFields) {
        guard let kind = fields.string("kind") else { return nil }
        card = fields.text("card")
        self.kind = kind
        id = fields.text("id")
        name = fields.text("name")
        width = fields.int("width")
        height = fields.int("height")
        problem = fields.text("problem")
    }
}

/// How work ended that a call left running.
public struct ChatBackgroundEnd: Sendable, Equatable {
    /// `completed`, `cancelled`, `failed` or `lost`.
    public var end: String
    public var reason: String?
    public var exitCode: Int?
    public var output: String?
    public var endedAt: Date?

    public init(end: String, reason: String? = nil, exitCode: Int? = nil, output: String? = nil, endedAt: Date? = nil) {
        self.end = end
        self.reason = reason
        self.exitCode = exitCode
        self.output = output
        self.endedAt = endedAt
    }
}

public struct ChatApproval: Sendable, Equatable, Identifiable {
    public var id: String
    public var tool: String
    public var arguments: [String: ChatJSON]
    /// The exact text of numbers, by their JSON pointer in `arguments`.
    public var exactNumbers: [String: String]
    /// Whether "allow for this chat" can cover the tool.
    public var chatRule: Bool
    /// Whether a note with a yes reaches the agent.
    public var takesComment: Bool
    public var autoReviewDenied: Bool
    public var schedule: [String: ChatJSON]?
    public var pullRequest: [String: ChatJSON]?
    public var parentID: String?
    public var kind: String?
    public var title: String?
    public var detail: String?
    public var reason: String?
    /// Whether the answer counts only for this call.
    public var onceOnly: Bool
    public var sessionWarning: String?
    /// The answers that are possible; empty means all.
    public var options: [String]

    init?(_ fields: inout ChatFields) {
        guard let id = fields.text("id"), let tool = fields.string("tool"),
            let arguments = fields.json("arguments")?.object
        else { return nil }
        self.id = id
        self.tool = tool
        self.arguments = arguments
        exactNumbers = fields.json("exact_numbers")?.object?.compactMapValues(\.string) ?? [:]
        chatRule = fields.flag("chat_rule")
        takesComment = fields.flag("comment")
        autoReviewDenied = fields.json("auto_review")?.object?["denied"]?.bool ?? false
        schedule = fields.json("schedule")?.object
        pullRequest = fields.json("pull_request")?.object
        parentID = fields.text("parent_id")
        kind = fields.text("kind")
        title = fields.text("title")
        detail = fields.text("detail")
        reason = fields.text("reason")
        onceOnly = fields.bool("session_scope") == false
        sessionWarning = fields.text("session_warning")
        options = fields.strings("options") ?? []
        _ = fields.json("native")
    }
}

public struct ChatInputRequest: Sendable, Equatable, Identifiable {
    public var id: String
    public var questions: [ChatQuestion]
    public var parentID: String?
    /// The turn no longer waits. An answer can still go as the next message.
    public var expired = false

    init?(_ fields: inout ChatFields) {
        guard let id = fields.text("request_id"), let questions = fields.list("questions", ChatQuestion.init),
            !questions.isEmpty
        else { return nil }
        self.id = id
        self.questions = questions
        parentID = fields.text("parent_id")
    }
}

public struct ChatQuestion: Sendable, Equatable, Identifiable {
    public struct Option: Sendable, Equatable {
        public var label: String
        public var description: String
    }

    public var id: String
    public var question: String
    public var header: String
    public var options: [Option]
    public var multiSelect: Bool
    public var optional: Bool
    public var skippable: Bool
    /// The question takes only accept or decline.
    public var confirm: Bool
    /// The web page to open before the answer.
    public var link: URL?

    init?(_ fields: inout ChatFields) {
        guard let id = fields.text("id") else { return nil }
        self.id = id
        question = fields.string("question") ?? ""
        header = fields.string("header") ?? ""
        options =
            fields.list("options") { option in
                option.text("label").map { Option(label: $0, description: option.string("description") ?? "") }
            } ?? []
        multiSelect = fields.flag("multi_select")
        optional = fields.flag("optional")
        skippable = fields.flag("skippable")
        confirm = fields.flag("confirm")
        // Another scheme could open an app.
        link = fields.text("link").flatMap(URL.init(string:)).flatMap {
            ["http", "https"].contains($0.scheme?.lowercased() ?? "") ? $0 : nil
        }
    }
}

public struct ChatTodoStep: Sendable, Equatable {
    public enum Status: String, Sendable {
        case pending, inProgress = "in_progress", completed
    }

    public var step: String
    public var status: Status
    public var activeForm: String?

    init?(_ fields: inout ChatFields) {
        guard let step = fields.text("step") else { return nil }
        self.step = step
        status = fields.string("status").flatMap(Status.init) ?? .pending
        activeForm = fields.text("active_form")
    }
}

public struct ChatStartStep: Sendable, Equatable, Identifiable {
    public var id: String
    public var state: String
    public var isNew: Bool
    public var savedCopy: Bool
    public var problem: String?

    private static let ids: Set = ["repository", "setup", "sandbox", "agent", "traffic", "traffic_unknown"]
    private static let states: Set = ["waiting", "active", "done", "skipped", "failed"]

    /// The app has no words for another step or state, so such a step drops out.
    init?(_ fields: inout ChatFields) {
        guard let id = fields.string("id"), let state = fields.string("state"), Self.ids.contains(id),
            Self.states.contains(state)
        else { return nil }
        self.id = id
        self.state = state
        isNew = fields.flag("new")
        savedCopy = fields.flag("saved_copy")
        problem = fields.text("problem")
    }
}

public struct ChatContextUsage: Sendable, Equatable {
    public var usedTokens: Int?
    public var contextWindow: Int?
    public var costUSD: Double?

    init(_ fields: inout ChatFields) {
        usedTokens = fields.int("used_tokens")
        contextWindow = fields.int("context_window")
        costUSD = fields.double("cost_usd")
        // The app shows only the total, so the details of the split have no type.
        for name in [
            "auto_compact_threshold", "buffer_tokens", "rows", "count_method", "input_tokens", "cached_input_tokens",
            "output_tokens", "reasoning_tokens", "turn_tokens",
        ] { _ = fields.json(name) }
    }
}

/// The summary that stands in for the messages before the one that holds it.
public struct ChatCompaction: Sendable, Equatable {
    public var summary: String
    public var reason: String
    public var summarizedTurns: Int
    public var tokensBefore: Int
    public var tokensAfter: Int
    public var cents: Double?
}

public struct ChatNotice: Sendable, Equatable {
    public struct AccountLimit: Sendable, Equatable {
        public var provider: String
        public var accountID: String
        public var otherIDs: [String]
        public var resetsAt: Date?
    }

    /// `info`, `warning` or `error`.
    public var level: String
    public var kind: String
    /// Empty when the app has its own words for the kind.
    public var message: String
    public var retryIn: Double?
    public var limit: AccountLimit?

    init(level: String, kind: String) {
        self.level = level
        self.kind = kind
        message = ""
    }

    init?(_ fields: inout ChatFields) {
        guard let kind = fields.string("kind"), let level = fields.string("level"),
            let message = fields.string("message")
        else { return nil }
        self.kind = kind
        self.level = ["warning", "error"].contains(level) ? level : "info"
        self.message = message
        retryIn = fields.double("retry_in_s")
        limit = Self.limit(fields.json("limit"))
        _ = fields.json("at")
    }

    private static func limit(_ json: ChatJSON?) -> AccountLimit? {
        guard let object = json?.object, let provider = object["provider"]?.string,
            let account = object["account"]?.object?["id"]?.string, let others = object["others"]?.array
        else { return nil }
        let ids = others.compactMap { $0.object?["id"]?.string }
        guard !ids.isEmpty else { return nil }
        let resets = object["resets_at"]?.double.map { Date(timeIntervalSince1970: $0) }
        return AccountLimit(provider: provider, accountID: account, otherIDs: ids, resetsAt: resets)
    }
}

public struct ChatGoal: Sendable, Equatable {
    public var objective: String
    public var status: String
}

/// What a turn used and what it cost. Nil means not known.
public struct ChatStats: Sendable, Equatable {
    public var inputTokens: Int?
    public var outputTokens: Int?
    public var cents: Double?
    public var durationMs: Int?
    /// Every field that the server sent, for a view with all details.
    public var all: [String: ChatJSON]

    init(_ object: [String: ChatJSON]) {
        inputTokens = object["input_tokens"]?.int
        outputTokens = object["output_tokens"]?.int
        cents = object["cents"]?.double
        durationMs = object["duration_ms"]?.int
        all = object
    }
}

public struct ChatDone: Sendable, Equatable {
    public var message: String
    public var model: String?
    public var servedModel: String?
    public var stats: ChatStats?

    init(_ fields: inout ChatFields) {
        message = fields.string("assistant_message") ?? ""
        model = fields.text("model")
        servedModel = fields.text("served_model")
        stats = fields.json("stats")?.object.map(ChatStats.init)
        for name in ["updated_from", "updated_at"] { _ = fields.json(name) }
    }
}

extension ChatEvent {
    /// Read a known event. Nil for another name, or when a field is missing that the event must have.
    init?(name: String, fields: inout ChatFields) {
        guard
            let event = Self.metaEvent(name, &fields) ?? Self.textEvent(name, &fields)
                ?? Self.toolEvent(name, &fields) ?? Self.requestEvent(name, &fields) ?? Self.reportEvent(name, &fields)
        else { return nil }
        self = event
    }

    private static func metaEvent(_ name: String, _ fields: inout ChatFields) -> ChatEvent? {
        switch name {
        case "conversation_meta":
            guard let id = fields.text("conversation_id"), let title = fields.string("title") else { return nil }
            for name in ["after_wake", "updated_from", "updated_at"] { _ = fields.json(name) }
            return .conversationMeta(
                id: id, title: title, turnID: fields.text("turn_id"), userMessageID: fields.int("user_message_id"))
        case "conversation_title":
            guard let id = fields.text("conversation_id"), let title = fields.string("title"),
                let cut = fields.string("cut_title")
            else { return nil }
            return .conversationTitle(conversationID: id, title: title, cutTitle: cut)
        case "done":
            return .done(ChatDone(&fields))
        case "turn_stats":
            return fields.json("stats")?.object.map { .turnStats(ChatStats($0)) }
        case "turn_billed":
            return .turnBilled
        case "turn_replay":
            return fields.int("last").map { .turnReplay(last: $0) }
        case "turn_end":
            return .turnEnd
        case "error":
            return .failure(
                code: fields.text("code"), message: fields.text("error"),
                parameters: fields.json("params")?.object ?? [:])
        default:
            return nil
        }
    }

    private static func textEvent(_ name: String, _ fields: inout ChatFields) -> ChatEvent? {
        switch name {
        case "message_patch":
            let commentary = fields.string("phase") == "commentary"
            return ChatTextPatch(&fields).map { .messagePatch($0, commentary: commentary) }
        case "message_reset":
            return .messageReset
        case "reasoning_patch":
            return ChatTextPatch(&fields).map { .reasoningPatch($0) }
        case "thinking_summary":
            guard let index = fields.int("index"), let text = fields.text("text") else { return nil }
            return .thinkingSummary(index: index, text: text)
        case "plan":
            return fields.text("text").map { .plan($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        case "steer_applied":
            guard let ids = fields.strings("ids"), let text = fields.string("text") else { return nil }
            _ = fields.json("model_parts")
            return .steerApplied(ids: ids, text: text, messageID: fields.int("message_id"))
        default:
            return nil
        }
    }

    private static func toolEvent(_ name: String, _ fields: inout ChatFields) -> ChatEvent? {
        switch name {
        case "tool_names":
            return fields.strings("names").map { .toolNames($0) }
        case "tool_pending":
            guard let index = fields.int("index"), let tool = fields.text("tool") else { return nil }
            return .toolPending(index: index, tool: tool)
        case "tool_args_patch":
            guard let index = fields.int("index"), let chunk = fields.string("chunk") else { return nil }
            _ = fields.json("tool")
            return .toolArgumentsPatch(index: index, chunk: chunk)
        case "tool_pending_clear":
            return .toolPendingClear
        case "tool_start":
            return ChatToolStart(&fields).map { .toolStart($0) }
        case "tool_output":
            guard let id = fields.text("id"), let chunk = fields.string("chunk") else { return nil }
            return .toolOutput(id: id, chunk: chunk, skipped: fields.flag("skipped"))
        case "tool_end":
            return ChatToolEnd(&fields).map { .toolEnd($0) }
        case "background_end":
            guard let id = fields.text("id"), let end = fields.text("backgroundEnd") else { return nil }
            let milliseconds = fields.double("backgroundEndedAt")
            return .backgroundEnd(
                id: id,
                end: ChatBackgroundEnd(
                    end: end, reason: fields.text("backgroundReason"), exitCode: fields.int("backgroundExitCode"),
                    output: fields.text("backgroundOutput"),
                    endedAt: milliseconds.map { Date(timeIntervalSince1970: $0 / 1000) }),
                report: fields.text("backgroundReport"))
        case "subagent_waiting":
            guard let id = fields.text("id"), let waiting = fields.bool("waiting") else { return nil }
            return .subagentWaiting(id: id, waiting: waiting)
        default:
            return nil
        }
    }

    private static func requestEvent(_ name: String, _ fields: inout ChatFields) -> ChatEvent? {
        switch name {
        case "pending_approval":
            return ChatApproval(&fields).map { .pendingApproval($0) }
        case "approval_resolved":
            guard let id = fields.text("id"), let approved = fields.bool("approved") else { return nil }
            _ = fields.json("note")
            return .approvalResolved(
                id: id, tool: fields.string("tool") ?? "", approved: approved,
                forChat: fields.string("scope") == "conversation", autoReviewDenied: fields.flag("auto_review_denied"),
                expired: fields.flag("expired"))
        case "approval_expired":
            return fields.text("id").map { .approvalExpired(id: $0) }
        case "user_input_request":
            return ChatInputRequest(&fields).map { .inputRequest($0) }
        case "user_input_resolved":
            guard let id = fields.text("request_id") else { return nil }
            return .inputResolved(requestID: id, expired: fields.flag("expired"))
        case "user_input_undelivered":
            guard let questions = fields.list("questions", ChatQuestion.init),
                let answers = fields.json("answers")?.object
            else { return nil }
            return .inputUndelivered(
                questions: questions, answers: answers.mapValues { $0.array?.compactMap(\.string) ?? [] })
        default:
            return nil
        }
    }

    private static func reportEvent(_ name: String, _ fields: inout ChatFields) -> ChatEvent? {
        switch name {
        case "media_notice":
            return fields.strings("reference_ids").map { .mediaNotice(referenceIDs: $0) }
        case "start_steps":
            return fields.list("steps", ChatStartStep.init).map { .startSteps($0) }
        case "todo_update":
            guard let steps = fields.list("steps", ChatTodoStep.init) else { return nil }
            return .todoUpdate(
                explanation: fields.string("explanation") ?? "",
                steps: fields.string("status") == "superseded" ? [] : steps)
        case "context_usage":
            let live = fields.flag("live")
            return .contextUsage(ChatContextUsage(&fields), live: live)
        case "compaction_start":
            guard let reason = fields.string("reason") else { return nil }
            for name in ["kept_turns", "tokens_before", "source"] { _ = fields.json(name) }
            return .compactionStart(reason: reason, summarizedTurns: fields.int("summarized_turns"))
        case "compaction":
            return compactionEvent(&fields)
        case "compaction_error":
            for name in ["reason", "source", "provider"] { _ = fields.json(name) }
            return .compactionError(cents: fields.double("cents"))
        case "provider_notice":
            return ChatNotice(&fields).map { .notice($0) }
        case "prompt_suggestions":
            return fields.strings("suggestions").map { .suggestions($0) }
        case "goal_update":
            guard let objective = fields.string("objective") else { return nil }
            return .goal(ChatGoal(objective: objective, status: fields.string("status") ?? ""))
        default:
            return nil
        }
    }

    private static func compactionEvent(_ fields: inout ChatFields) -> ChatEvent? {
        guard let summary = fields.string("summary") else { return nil }
        if fields.string("source") == "cli" {
            _ = fields.json("trigger")
            return .cliCompaction
        }
        for name in ["context_window", "input_tokens", "output_tokens", "created_at"] { _ = fields.json(name) }
        let entry = ChatCompaction(
            summary: summary.trimmingCharacters(in: .whitespacesAndNewlines), reason: fields.string("reason") ?? "",
            summarizedTurns: fields.int("summarized_turns") ?? 0, tokensBefore: fields.int("tokens_before") ?? 0,
            tokensAfter: fields.int("tokens_after") ?? 0, cents: fields.double("cents"))
        return .compaction(entry, keptTurns: fields.int("kept_turns") ?? 0)
    }
}
