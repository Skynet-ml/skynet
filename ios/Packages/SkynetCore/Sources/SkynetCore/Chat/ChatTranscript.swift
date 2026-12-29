import Foundation

/// The chat on the screen: its messages and what the running turn waits for.
///
/// `apply` gives the same result as the web app for the same events. The recorded streams in
/// `contracts/chat-stream/fixtures` prove it for both.
public struct ChatTranscript: Sendable, Equatable {
    public enum State: String, Sendable {
        case idle, streaming, done, error
        /// The user stopped the turn.
        case stopped
        /// The stream closed, and nobody said how the turn ended.
        case lost
    }

    public struct Compacting: Sendable, Equatable {
        public var isManual: Bool
        public var summarizedTurns: Int?
    }

    public private(set) var state: State = .idle
    public private(set) var errorCode: String?
    /// The server's own text, which the app shows only for a code that it does not know.
    public private(set) var errorMessage: String?
    public private(set) var errorParameters: [String: ChatJSON] = [:]
    public private(set) var conversationID: String?
    public private(set) var title = ""
    public private(set) var turnID: String?
    public private(set) var messages: [ChatMessage]
    public private(set) var approvals: [ChatApproval] = []
    public private(set) var inputs: [ChatInputRequest] = []
    public private(set) var compacting: Compacting?
    public private(set) var context: ChatContextUsage?
    public private(set) var goal: ChatGoal?
    public private(set) var suggestions: [String] = []
    /// The tools that the user allowed for the rest of this chat.
    public private(set) var allowedTools: Set<String> = []

    /// Where the user's message of the turn is.
    private var userIndex = 0
    /// The messages that the turn's history holds, to find where a compaction ends.
    private var history: [Int] = []
    private var replyIndex: Int?
    private var replyBeforeSteer: String?
    private var appliedSteers: Set<String> = []
    /// The pending call at each index of the model's step.
    private var pending: [Int: String] = [:]
    private var pendingCount = 0

    public init(conversationID: String? = nil, title: String = "", messages: [ChatMessage] = []) {
        self.conversationID = conversationID
        self.title = title
        self.messages = messages
    }

    /// A name that the person gave the chat. No event of a turn tells it.
    mutating func rename(_ title: String) { self.title = title }

    /// Start a turn with a new user message, or join the turn of the last user message.
    public mutating func startTurn(_ text: String? = nil) {
        if let text { messages.append(ChatMessage(role: .user, text: text)) }
        userIndex = messages.lastIndex { $0.role == .user && !$0.isSteer } ?? 0
        let first = messages.prefix(userIndex + 1).lastIndex { $0.compaction != nil } ?? 0
        history = (first..<userIndex).filter { index in
            !messages[index].text.trimmed.isEmpty || !messages[index].tools.isEmpty
        }
        messages.append(ChatMessage(role: .assistant, text: ""))
        state = .streaming
        (errorCode, errorMessage, errorParameters, turnID) = (nil, nil, [:], nil)
        (replyIndex, replyBeforeSteer, compacting) = (nil, nil, nil)
        (approvals, appliedSteers, pending) = ([], [], [:])
        inputs.removeAll { !$0.expired }
    }

    // MARK: Events

    /// Apply the turn's next event. After the turn's end, only its late events count.
    public mutating func apply(_ event: ChatEvent) {
        if case let .conversationTitle(id, new, cut) = event {
            if !new.isEmpty, id == conversationID, title == cut { title = new }
            return
        }
        if case let .turnStats(stats) = event {
            if let replyIndex { messages[replyIndex].stats = stats }
            return
        }
        guard state == .streaming else { return }
        switch event {
        case let .conversationMeta(id, title, turnID, userMessageID):
            conversationID = id
            self.title = title
            self.turnID = turnID
            if let userMessageID, messages.indices.contains(userIndex) { messages[userIndex].id = userMessageID }
        case let .contextUsage(usage, live):
            applyContext(usage, live: live)
        case let .suggestions(new):
            suggestions = new
        case let .goal(new):
            goal = new
        case let .compactionStart(reason, turns):
            compacting = Compacting(isManual: reason == "manual", summarizedTurns: turns)
        case let .compaction(entry, keptTurns):
            applyCompaction(entry, keptTurns: keptTurns)
        case let .compactionError(cents):
            if let cents, cents > 0 { messages[userIndex].sideCents += cents }
            compacting = nil
        case .cliCompaction:
            compacting = nil
            editReply { $0.notices.append(ChatNotice(level: "info", kind: "compaction")) }
        case let .notice(notice):
            guard !notice.message.isEmpty || notice.textKey != nil else { return }
            editReply { $0.notices.append(notice) }
        case let .steerApplied(ids, text, messageID):
            applySteer(ids, text, messageID)
        case let .done(done):
            finish(done)
        case let .failure(code, message, parameters):
            errorParameters = parameters
            fail(.error, code: code, message: message)
        default:
            applyText(event)
            applyTool(event)
            applyRequest(event)
        }
    }

    /// The user stopped the turn. Later events of the stream change nothing.
    public mutating func stop() {
        guard state == .streaming else { return }
        state = .stopped
        compacting = nil
        approvals = []
        inputs.removeAll { !$0.expired }
        cutTodos()
        editReply {
            $0.closeThinking()
            $0.endTools(.stopped)
        }
    }

    /// The stream closed with no end, and the client gave up. The server can still have the whole reply.
    public mutating func loseConnection() {
        guard state == .streaming else { return }
        fail(.lost, code: nil, message: nil)
    }

    private mutating func editReply(_ edit: (inout ChatMessage) -> Void) {
        guard messages.last?.role == .assistant else { return }
        edit(&messages[messages.count - 1])
    }

    /// Edit a call that runs in the newest reply.
    private mutating func editRunning(_ id: String, _ edit: (inout ChatToolCall) -> Void) {
        editReply { reply in
            guard let index = reply.tools.firstIndex(where: { $0.id == id && $0.status == .running }) else { return }
            edit(&reply.tools[index])
        }
    }

    /// Edit a call of any message; a call of an earlier turn can still have work that runs.
    private mutating func editCall(_ id: String, _ edit: (inout ChatToolCall, _ children: Int) -> Void) {
        for message in messages.indices.reversed() {
            guard let index = messages[message].tools.firstIndex(where: { $0.id == id }) else { continue }
            let children = messages[message].tools.count { $0.parentID == id }
            edit(&messages[message].tools[index], children)
            return
        }
    }

    private mutating func applyText(_ event: ChatEvent) {
        switch event {
        case let .reasoningPatch(patch):
            if let parent = patch.parentID {
                addTranscript(parent, .thinking, patch)
            } else {
                editReply { $0.addThinking(patch) }
            }
        case let .messagePatch(patch, commentary):
            if let parent = patch.parentID {
                addTranscript(parent, .text, patch)
                editRunning(parent) { $0.addOutput(patch.chunk, replace: patch.replace) }
            } else if commentary {
                editReply { $0.addNarration(patch) }
            } else {
                editReply {
                    if $0.text.isEmpty { $0.closeThinking() }
                    $0.text.cutTail(patch.replace)
                    $0.text += patch.chunk
                }
            }
        case .messageReset:
            editReply {
                $0.text = ""
                // The text that ended the thinking is gone, and no call came after it.
                if let last = $0.thinking.last, last.afterTools == $0.tools.count {
                    $0.thinking[$0.thinking.count - 1].isOpen = true
                }
            }
        case let .thinkingSummary(index, text):
            summarizeThinking(index, text)
        case let .plan(text):
            if !text.isEmpty { editReply { $0.plan = text } }
        case let .todoUpdate(explanation, steps):
            editReply { $0.todos = ChatMessage.Todos(explanation: explanation, steps: steps) }
        case let .startSteps(steps):
            guard !steps.isEmpty else { return }
            // A steer cuts the turn into more replies, but the turn has one start.
            let held = messages.indices.first { $0 > userIndex && !messages[$0].startSteps.isEmpty }
            if let held { messages[held].startSteps = steps } else { editReply { $0.startSteps = steps } }
        default:
            break
        }
    }

    private mutating func applyTool(_ event: ChatEvent) {
        switch event {
        case let .toolPending(index, tool):
            pendingCount += 1
            let call = ChatToolCall(id: "pending:\(pendingCount)", tool: tool, status: .pending)
            pending[index] = call.id
            editReply {
                $0.closeThinking()
                $0.tools.append(call)
            }
        case let .toolArgumentsPatch(index, chunk):
            guard let id = pending[index] else { return }
            editReply { reply in
                guard let at = reply.tools.firstIndex(where: { $0.id == id }) else { return }
                let earlier = reply.tools[at].arguments["content"]?.string ?? ""
                reply.tools[at].arguments["content"] = .string(earlier + chunk)
            }
        case .toolPendingClear:
            pending = [:]
            editReply { $0.dropPendingTools() }
        case let .toolStart(start):
            editReply {
                $0.closeThinking()
                $0.place(ChatToolCall(start))
            }
        case let .toolOutput(id, chunk, skipped):
            editRunning(id) { $0.addOutput(chunk, skipped: skipped) }
        case let .toolEnd(end):
            editReply { reply in
                guard let index = reply.tools.firstIndex(where: { $0.id == end.id }) else { return }
                reply.tools[index].end(end)
            }
            // A stopped subagent ends its waiting call with no answer to its approval.
            approvals.removeAll { $0.id == end.id }
        case let .backgroundEnd(id, end, report):
            editCall(id) { call, children in
                call.backgroundEnd = end
                guard let report else { return }
                if let last = call.transcript.last, last.kind == .text, last.text.trimmed == report { return }
                call.transcript.append(.init(kind: .text, text: report, afterTools: children))
            }
        case let .subagentWaiting(id, waiting):
            editCall(id) { call, _ in call.isWaiting = waiting }
        default:
            break
        }
    }

    private mutating func applyRequest(_ event: ChatEvent) {
        switch event {
        case let .pendingApproval(approval):
            if approval.autoReviewDenied { editReply { $0.mark(approval.id) { $0.autoReviewDenied = true } } }
            approvals.removeAll { $0.id == approval.id }
            approvals.append(approval)
        case let .approvalResolved(id, tool, approved, forChat, autoReviewDenied, _):
            if approved && forChat { allowedTools.insert(tool) }
            editReply {
                $0.mark(id) {
                    if approved {
                        $0.autoReviewDenied = false
                    } else if autoReviewDenied {
                        $0.autoReviewDenied = true
                    } else {
                        $0.declined = true
                    }
                }
            }
            approvals.removeAll { $0.id == id }
        case let .approvalExpired(id):
            approvals.removeAll { $0.id == id }
        case let .inputRequest(request):
            inputs.removeAll { $0.id == request.id }
            inputs.append(request)
        case let .inputResolved(id, expired):
            guard let index = inputs.firstIndex(where: { $0.id == id }) else { return }
            var request = inputs.remove(at: index)
            guard expired else { return }
            request.expired = true
            inputs.append(request)
        default:
            break
        }
    }

    // MARK: Parts of the events

    private mutating func applyContext(_ usage: ChatContextUsage, live: Bool) {
        let earlier = live ? context : nil
        context = usage
        // A report in the middle of the turn does not name what did not change.
        context?.contextWindow = usage.contextWindow ?? earlier?.contextWindow
        context?.costUSD = usage.costUSD ?? earlier?.costUSD
    }

    private mutating func applyCompaction(_ entry: ChatCompaction, keptTurns: Int) {
        compacting = nil
        guard !entry.summary.isEmpty else { return }
        if keptTurns <= 0 {
            messages[userIndex].compaction = entry
        } else if keptTurns <= history.count {
            messages[history[history.count - keptTurns]].compaction = entry
        }
    }

    private mutating func addTranscript(
        _ id: String, _ kind: ChatToolCall.TranscriptPart.Kind, _ patch: ChatTextPatch
    ) {
        let children = messages.last?.tools.count { $0.parentID == id } ?? 0
        editRunning(id) { $0.addTranscript(kind, patch, afterTools: children) }
    }

    /// Count the parts of the thinking over all replies of the turn, as the server does.
    private mutating func summarizeThinking(_ index: Int, _ text: String) {
        var seen = 0
        for message in messages.indices where message > userIndex {
            for part in messages[message].thinking.indices where !messages[message].thinking[part].text.isEmpty {
                if seen == index {
                    messages[message].thinking[part].summary = text
                    return
                }
                seen += 1
            }
        }
    }

    private mutating func applySteer(_ ids: [String], _ text: String, _ messageID: Int?) {
        let fresh = ids.contains { !appliedSteers.contains($0) }
        appliedSteers.formUnion(ids)
        guard fresh, !text.trimmed.isEmpty, messages.last?.role == .assistant else { return }
        editReply {
            $0.dropPendingTools()
            $0.closeThinking()
        }
        let last = messages[messages.count - 1]
        replyBeforeSteer = (replyBeforeSteer ?? "") + last.text
        var next = ChatMessage(role: .assistant, text: "")
        if !last.hasWork && last.narration.isEmpty && last.startSteps.isEmpty {
            messages.removeLast()
            next.todos = last.todos
        }
        var steer = ChatMessage(role: .user, text: text, id: messageID)
        steer.isSteer = true
        messages += [steer, next]
    }

    private mutating func finish(_ done: ChatDone) {
        state = .done
        endRequests()
        editReply {
            $0.dropPendingTools()
            $0.closeThinking()
        }
        for message in messages.indices {
            for tool in messages[message].tools.indices where messages[message].tools[tool].status == .running {
                messages[message].tools[tool].settle()
            }
        }
        guard let last = messages.last, last.role == .assistant else { return }
        var reply = done.message
        if let earlier = replyBeforeSteer {
            // The server's reply repeats the text before the steer, which is in an earlier message.
            if !earlier.isEmpty, reply.hasPrefix(earlier) {
                reply = String(reply.dropFirst(earlier.count).drop(while: \.isWhitespace))
            }
            if !last.text.isEmpty { reply = last.text }
            if reply.isEmpty, !last.hasWork, last.narration.isEmpty, last.todos == nil {
                messages.removeLast()
                return
            }
        }
        editReply {
            if !reply.isEmpty { $0.text = reply }
            $0.model = done.model
            $0.servedModel = done.servedModel
            $0.stats = done.stats
        }
        replyIndex = messages.count - 1
    }

    private mutating func fail(_ end: State, code: String?, message: String?) {
        state = end
        errorCode = code
        errorMessage = message
        compacting = nil
        endRequests()
        cutTodos()
        editReply {
            $0.dropPendingTools()
            $0.closeThinking()
        }
        guard let last = messages.last, last.role == .assistant else { return }
        let keepsPart = replyBeforeSteer != nil && (last.plan != nil || !last.narration.isEmpty)
        if last.text.isEmpty, last.tools.isEmpty, last.thinking.isEmpty, last.todos == nil, !keepsPart {
            messages.removeLast()
        } else if last.tools.contains(where: { $0.status == .running }) {
            // The server ends the work of a deleted chat as the user's stop does.
            let cause: ChatMessage.EndCause =
                end == .lost ? .lost : code == "agent.conversation.deleted" ? .stopped : .failed
            editReply { $0.endTools(cause) }
        }
    }

    /// The turn that would take an answer is over.
    private mutating func endRequests() {
        approvals = []
        for index in inputs.indices { inputs[index].expired = true }
    }

    private mutating func cutTodos() {
        let index = messages.lastIndex { $0.todos != nil || ($0.role == .user && !$0.isSteer) }
        if let index { messages[index].todos?.cutShort = true }
    }
}

extension ChatMessage {
    /// Why a turn ended before its end.
    enum EndCause {
        case stopped, failed, lost
    }

    fileprivate mutating func addThinking(_ patch: ChatTextPatch) {
        if let last = thinking.last, last.isOpen {
            thinking[thinking.count - 1].text.cutTail(patch.replace)
            thinking[thinking.count - 1].text += patch.chunk
        } else {
            thinking.append(Part(text: patch.chunk, afterTools: tools.count, isOpen: true))
        }
    }

    fileprivate mutating func addNarration(_ patch: ChatTextPatch) {
        if let last = narration.last, patch.replace > 0 || last.afterTools == tools.count {
            narration[narration.count - 1].text.cutTail(patch.replace)
            narration[narration.count - 1].text += patch.chunk
        } else {
            narration.append(Part(text: patch.chunk, afterTools: tools.count))
        }
    }

    /// Add a call that started. It takes the place of the first pending call of the same tool.
    fileprivate mutating func place(_ call: ChatToolCall) {
        // A pending call belongs to the chat's own agent, so a subagent's call never takes its place.
        let waiting = tools.firstIndex { $0.status == .pending && $0.tool == call.tool }
        if let waiting, call.parentID == nil { tools[waiting] = call } else { tools.append(call) }
    }

    fileprivate mutating func mark(_ id: String, _ edit: (inout ChatToolCall) -> Void) {
        guard let index = tools.firstIndex(where: { $0.id == id }) else { return }
        edit(&tools[index])
    }

    /// End the calls of a turn that did not finish, as the server stores them for the same cause.
    fileprivate mutating func endTools(_ cause: EndCause) {
        dropPendingTools()
        var scripts: Set<String> = []
        for index in tools.indices {
            let call = tools[index]
            if call.isScript || call.parentID.map(scripts.contains) == true { scripts.insert(call.id) }
            tools[index].cut(cause, inScript: scripts.contains(call.id))
        }
    }
}

extension ChatToolCall {
    /// End a call that has no end in a turn that finished: nobody saw how its work ended.
    fileprivate mutating func settle() {
        status = .done
        guard kind == "subagent" || kind == "command" else { return }
        background = true
        backgroundEnd = ChatBackgroundEnd(end: "lost", reason: "turn_ended")
    }

    fileprivate mutating func cut(_ cause: ChatMessage.EndCause, inScript: Bool) {
        guard status == .running else {
            // Work that runs only during the reply ends with it.
            if background, canStop == false, backgroundEnd == nil {
                backgroundEnd = ChatBackgroundEnd(
                    end: "lost", reason: cause == .lost ? "connection_lost" : "cli_closed")
            }
            return
        }
        let isSubagent = kind == "subagent"
        let stoppedImage = cause == .stopped && kind == "image_generation"
        if stoppedImage || (inScript && !isSubagent && !isCommand) {
            status = .stopped
        } else if cause == .failed || (!isSubagent && !isCommand) {
            status = .error
        } else if isCommand {
            status = .done
            background = true
            backgroundEnd =
                cause == .stopped
                ? ChatBackgroundEnd(end: "cancelled", reason: "user")
                : ChatBackgroundEnd(end: "lost", reason: "connection_lost")
        } else if cause == .stopped {
            status = .stopped
        } else {
            status = .error
            backgroundEnd = ChatBackgroundEnd(end: "lost", reason: "connection_lost")
        }
    }
}

extension String {
    fileprivate var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}
