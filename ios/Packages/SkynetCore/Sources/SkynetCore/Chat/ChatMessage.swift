import Foundation

/// One message of a chat, stored or live.
public struct ChatMessage: Sendable, Equatable {
    public enum Role: String, Sendable {
        case user, assistant
    }

    /// A part of the thinking or of the progress text, with its place among the calls.
    public struct Part: Sendable, Equatable {
        public var text: String
        /// How many calls the message had when the part began.
        public var afterTools: Int
        /// One line on what a part of the thinking worked out.
        public var summary: String?
        /// Whether more thinking still goes into this part.
        var isOpen = false
    }

    public struct Todos: Sendable, Equatable {
        public var explanation: String
        public var steps: [ChatTodoStep]
        /// The turn of the list did not end well.
        public var cutShort = false
    }

    public var role: Role
    public var text: String
    /// The stored message's id, when the server gave it.
    public var id: Int?
    /// When the server stored the message; nil for a live reply.
    public var createdAt: Date?
    /// The places of a user message that the user did not write.
    public var modelParts: [ChatWrittenText.Part] = []
    /// The files that the user sent with the message.
    public var media: [ChatToolMedia] = []
    /// A user message that went into a running turn.
    public var isSteer = false
    /// The summary that stands in for every message before this one.
    public var compaction: ChatCompaction?
    /// The cost of summary calls that gave no summary.
    public var sideCents: Double = 0
    public var thinking: [Part] = []
    public var narration: [Part] = []
    public var plan: String?
    public var startSteps: [ChatStartStep] = []
    public var tools: [ChatToolCall] = []
    public var todos: Todos?
    public var notices: [ChatNotice] = []
    public var model: String?
    public var servedModel: String?
    public var stats: ChatStats?

    public init(role: Role, text: String, id: Int? = nil) {
        self.role = role
        self.text = text
        self.id = id
    }

    /// Whether the message holds work of the agent.
    var hasWork: Bool {
        !text.isEmpty || !tools.isEmpty || !thinking.isEmpty || plan != nil
    }

    /// End the open part of the thinking. A part that got no text goes.
    mutating func closeThinking() {
        guard let last = thinking.last, last.isOpen else { return }
        if last.text.isEmpty {
            thinking.removeLast()
        } else {
            thinking[thinking.count - 1].isOpen = false
        }
    }

    /// Drop the calls that never started, and move the parts after them back.
    mutating func dropPendingTools() {
        let dropped = tools.indices.filter { tools[$0].status == .pending }
        guard !dropped.isEmpty else { return }
        tools.removeAll { $0.status == .pending }
        for index in thinking.indices {
            thinking[index].afterTools -= dropped.count { $0 < thinking[index].afterTools }
        }
        for index in narration.indices {
            narration[index].afterTools -= dropped.count { $0 < narration[index].afterTools }
        }
    }
}

/// One call of a tool, as its row shows it.
public struct ChatToolCall: Sendable, Equatable, Identifiable {
    public enum Status: String, Sendable {
        /// The model still writes the call.
        case pending
        case running, done, error, stopped
    }

    /// One part of a subagent's own text or thinking.
    public struct TranscriptPart: Sendable, Equatable {
        public enum Kind: String, Sendable {
            case text, thinking
        }

        public var kind: Kind
        public var text: String
        /// How many of the subagent's own calls came before it.
        public var afterTools: Int
    }

    /// The server's id. A pending call has a local one.
    public var id: String
    public var tool: String
    public var status: Status
    public var reason = ""
    public var kind: String?
    public var parentID: String?
    public var arguments: [String: ChatJSON] = [:]
    /// The live output of a running call: only its newest part.
    public var output = ""
    public var result: ChatJSON = .null
    public var changes: [ChatFileChange] = []
    public var exitCode: Int?
    public var media: [ChatToolMedia] = []
    public var outcome: [String: ChatJSON] = [:]
    public var startFailure: String?
    public var canStop: Bool?
    /// A subagent waits for free memory on the server.
    public var isWaiting = false
    /// The call left work running.
    public var background = false
    public var backgroundEnd: ChatBackgroundEnd?
    public var transcript: [TranscriptPart] = []
    public var autoReviewDenied = false
    public var declined = false

    init(id: String, tool: String, status: Status) {
        self.id = id
        self.tool = tool
        self.status = status
    }

    init(_ start: ChatToolStart) {
        self.init(id: start.id, tool: start.tool, status: .running)
        reason = start.reason
        kind = start.kind
        parentID = start.parentID
        arguments = start.arguments
        canStop = start.canStop
    }

    /// Whether the call is a script; its own calls name it as their parent.
    var isScript: Bool { kind == "code" }
    var isCommand: Bool { kind == "command" || tool == "exec_command" }

    mutating func end(_ end: ChatToolEnd) {
        status =
            switch end.status {
            case .ok: .done
            case .stopped: .stopped
            case .error: .error
            }
        output = ""
        result = end.result
        if !end.changes.isEmpty { changes = end.changes }
        exitCode = end.exitCode ?? exitCode
        if !end.media.isEmpty { media = end.media }
        if end.background { background = true }
        if end.canStop == false { canStop = false }
        if !end.outcome.isEmpty { outcome = end.outcome }
        startFailure = end.startFailure ?? startFailure
    }

    /// The most live output that a row keeps, in UTF-16 units. Older text leaves from the start.
    static let outputLimit = 16_000

    mutating func addOutput(_ chunk: String, skipped: Bool = false, replace: Int = 0) {
        output.cutTail(replace)
        output += (skipped ? "\n…\n" : "") + chunk
        let extra = output.utf8.count > Self.outputLimit ? output.utf16.count - Self.outputLimit : 0
        if extra > 0 { output = String(output[output.utf16.index(output.startIndex, offsetBy: extra)...]) }
    }

    mutating func addTranscript(_ kind: TranscriptPart.Kind, _ patch: ChatTextPatch, afterTools: Int) {
        if let last = transcript.last, last.kind == kind, last.afterTools == afterTools {
            transcript[transcript.count - 1].text.cutTail(patch.replace)
            transcript[transcript.count - 1].text += patch.chunk
        } else if !patch.chunk.isEmpty {
            transcript.append(TranscriptPart(kind: kind, text: patch.chunk, afterTools: afterTools))
        }
    }
}

extension String {
    /// Drop the last `count` UTF-16 units, the unit in which the server counts.
    mutating func cutTail(_ count: Int) {
        guard count > 0 else { return }
        let end = utf16.index(endIndex, offsetBy: -count, limitedBy: startIndex) ?? startIndex
        self = String(self[..<end])
    }
}
