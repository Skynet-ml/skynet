import Foundation

/// One row of the chat's feed. Its id stays the same when the turn ends, when the stored chat replaces the
/// live one, and when older messages come in before it. So the list keeps its place.
public struct ChatRow: Sendable, Equatable, Identifiable {
    public enum Content: Sendable, Equatable {
        /// The messages before this place are condensed for the agent.
        case compaction(ChatCompaction)
        case user(ChatMessage)
        /// The next message got its answer from another model.
        case modelChange(ChatModelChange)
        case startSteps([ChatStartStep])
        case work(ChatWork)
        case plan(String)
        case todos(ChatMessage.Todos)
        case notice(ChatNotice)
        /// The agent's answer, as Markdown.
        case answer(String)
        /// The turn runs. The row counts the time.
        case working(since: Date)
        case ending(ChatEnding)
    }

    public let id: String
    public let content: Content
    /// The stored message of an answer. Nil while only this phone knows the answer.
    public var messageID: Int?
}

/// The model of the message before, and of this message.
public struct ChatModelChange: Sendable, Equatable {
    public let from: String
    public let to: String

    /// The changes by the place of the user message that each one comes before. Only an answer names a model,
    /// so a message with no answer yet changes nothing. A change on a hidden message waits for the next shown one.
    static func all(_ messages: [ChatMessage]) -> [Int: ChatModelChange] {
        var changes: [Int: ChatModelChange] = [:]
        let turns = messages.indices.filter { messages[$0].role == .user }
        // A page can begin with the reply of a cut turn.
        var last = messages[..<(turns.first ?? 0)].last { $0.anyModel != nil }?.anyModel
        var before: String?
        for (turn, end) in zip(turns, turns.dropFirst() + [messages.count]) {
            let model = messages[turn..<end].last { $0.anyModel != nil }?.anyModel
            if let model {
                if let last, last != model { before = before ?? last }
                last = model
            }
            guard !messages[turn].isHidden, let from = before, let to = last else { continue }
            if from != to { changes[turn] = ChatModelChange(from: from, to: to) }
            before = nil
        }
        return changes
    }
}

/// Why a turn has no whole answer.
public enum ChatEnding: Sendable, Equatable {
    /// `code` is the server's stable code. The server's text stays out: it can name prices.
    case failed(code: String?)
    /// The turn ended before its answer was whole: a stop, or the end of the server.
    case cut
    /// The connection is lost, and nobody knows yet how the turn ended.
    case lost
    /// Nothing answered the message.
    case unanswered
}

/// What the agent did for one answer. The feed folds it into one row.
public struct ChatWork: Sendable, Equatable {
    public enum Item: Sendable, Equatable, Identifiable {
        case thinking(index: Int, ChatMessage.Part)
        /// What the agent said between its calls.
        case narration(index: Int, ChatMessage.Part)
        case tool(ChatToolRow)
        /// Something of a newer server. The app has only its name.
        case unknown(name: String)

        public var id: String {
            switch self {
            case let .thinking(index, _): "thinking-\(index)"
            case let .narration(index, _): "narration-\(index)"
            case let .tool(row): "tool-\(row.id)"
            case let .unknown(name): "unknown-\(name)"
            }
        }
    }

    public let items: [Item]
    public let isRunning: Bool
    /// How long the whole turn took; nil when the server did not say.
    public let seconds: Double?
}

/// One call of a tool, with the calls that it made itself.
public struct ChatToolRow: Sendable, Equatable, Identifiable {
    public enum State: Sendable {
        /// The model still writes the call.
        case writing
        case running
        /// For an answer of the person, or for free memory on the server.
        case waiting
        /// The call is over, and its work still runs.
        case inBackground
        case done, failed, stopped, declined
    }

    public let call: ChatToolCall
    public let awaitsApproval: Bool
    public let children: [ChatToolRow]

    public var id: String { call.id }

    public var state: State {
        if call.declined || call.autoReviewDenied { return .declined }
        switch call.status {
        case .pending: return .writing
        case .running: return awaitsApproval || call.isWaiting ? .waiting : .running
        case .error: return .failed
        case .stopped: return .stopped
        case .done: break
        }
        guard call.background else { return .done }
        switch call.backgroundEnd?.end {
        case nil: return call.isWaiting ? .waiting : .inBackground
        case "completed": return .done
        case "cancelled": return .stopped
        default: return .failed
        }
    }

    /// The tool's name for a person, for a tool that the app has no words for.
    public var plainName: String {
        var name = call.tool[...]
        if name.hasPrefix("mcp__"), let end = name.dropFirst(6).range(of: "__") { name = name[end.upperBound...] }
        // A connector's tool can repeat the connector: "tavily__tavily_search".
        if let cut = name.range(of: "__"), name[cut.upperBound...].hasPrefix(name[..<cut.lowerBound] + "_") {
            name = name[cut.upperBound...]
        }
        for method in ["_post", "_get", "_put", "_delete", "_patch"] where name.hasSuffix(method) {
            name = name.dropLast(method.count)
            break
        }
        let words = name.split { $0 == "_" }.joined(separator: " ")
        return words.isEmpty ? call.tool : words
    }

    /// What went into the call; empty when it took nothing.
    public var input: String { call.arguments.isEmpty ? "" : ChatJSON.object(call.arguments).readable }

    /// The result, or the live output of a call that runs.
    public var result: String {
        guard call.result != .null else { return call.output }
        let text = call.result.readable
        return text.jsonOnMoreLines ?? text
    }
}

extension String {
    /// JSON that a tool wrote as one line, with a line for each value. Nil for any other text, and for a very
    /// long one. Only the spaces change: a parser would round large numbers and lose the order.
    var jsonOnMoreLines: String? {
        let text = utf8.drop { $0 == 32 }
        guard let first = text.first, first == UInt8(ascii: "{") || first == UInt8(ascii: "["),
            text.count <= 100_000, !text.contains(10), (try? JSONSerialization.jsonObject(with: Data(text))) != nil
        else { return nil }
        var result: [UInt8] = []
        var (depth, isInString, isEscaped, isOpen) = (0, false, false, false)
        func startLine() { result += [10] + Array(repeating: 32, count: 2 * depth) }
        for byte in text {
            if isInString {
                result.append(byte)
                if isEscaped {
                    isEscaped = false
                } else if byte == UInt8(ascii: "\\") {
                    isEscaped = true
                } else if byte == UInt8(ascii: "\"") {
                    isInString = false
                }
                continue
            }
            if byte == 32 || byte == 9 || byte == 13 { continue }
            let closes = byte == UInt8(ascii: "}") || byte == UInt8(ascii: "]")
            if closes { depth -= 1 }
            // An empty object or list stays on its line.
            if closes != isOpen, closes || isOpen { startLine() }
            isOpen = byte == UInt8(ascii: "{") || byte == UInt8(ascii: "[")
            if isOpen { depth += 1 }
            isInString = byte == UInt8(ascii: "\"")
            result.append(byte)
            if byte == UInt8(ascii: ",") { startLine() }
            if byte == UInt8(ascii: ":") { result.append(32) }
        }
        return String(decoding: result, as: UTF8.self)
    }
}

extension ChatJSON {
    /// The text of a string, and any other value as JSON on more lines.
    var readable: String {
        if let string { return string }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        return (try? encoder.encode(self)).map { String(decoding: $0, as: UTF8.self) } ?? ""
    }
}

extension ChatMessage {
    /// The first message of a turn. A steer goes into the turn that runs.
    var startsTurn: Bool { role == .user && !isSteer }

    /// A message that Skynet wrote in the person's name. The texts are the ones of the web's `screen-agent.ts`.
    var isHidden: Bool {
        guard role == .user else { return false }
        return text.hasPrefix("[The background work finished; I typed nothing.]")
            || text.hasPrefix("[The wizard opened this screen; I typed nothing.]")
            || text.hasPrefix("[The wizard went back to this screen for your request; I typed nothing.]")
    }

    /// The model that the person chose, or the one that answered.
    fileprivate var anyModel: String? { role == .user ? nil : model ?? servedModel }

    /// The server stores the model and the numbers of a turn only when it ends well.
    var isWhole: Bool { model != nil || stats != nil }
}

/// The names of messages that have no id yet.
struct ChatKeys {
    /// The name that a message had while it was live, by its stored id.
    private var names: [Int: String] = [:]

    /// One name for each message. A live reply takes its name from the message before it.
    func keys(_ messages: some Sequence<ChatMessage>) -> [String] {
        var last = "start"
        var count = 0
        return messages.map { message in
            if let id = message.id {
                (last, count) = (names[id] ?? "m\(id)", 0)
                return last
            }
            count += 1
            return "\(last)+\(count)"
        }
    }

    /// Give the stored copy of a live message the name that the live one has.
    mutating func adopt(_ stored: [ChatMessage], held: [ChatMessage]) {
        let live = Set(zip(held, keys(held)).lazy.filter { $0.0.id == nil }.map(\.1))
        guard !live.isEmpty else { return }
        for index in stored.indices.dropFirst() {
            guard let id = stored[index].id, names[id] == nil else { continue }
            let name = "\(keys(stored[..<index]).last ?? "")+1"
            if live.contains(name) { names[id] = name }
        }
    }
}

/// An event that this version does not know, with its place in the running turn.
struct ChatUnknownEvent: Equatable {
    var name: String
    var message: Int
    var afterTools: Int
}

/// The work of the reply that streams now. While its text grows, the work stays the same, and a turn can
/// have hundreds of calls. The comparison is short: arrays that share their storage are equal at once.
final class ChatWorkMemo {
    private var tools: [ChatToolCall] = []
    private var parts: [[ChatMessage.Part]] = []
    private var unknown: [ChatUnknownEvent] = []
    private var approvals: Set<String> = []
    private var items: [ChatWork.Item]?

    func items(
        _ message: ChatMessage, _ unknown: [ChatUnknownEvent], _ approvals: Set<String>, _ make: () -> [ChatWork.Item]
    ) -> [ChatWork.Item] {
        let parts = [message.thinking, message.narration]
        if let items, tools == message.tools, self.parts == parts, self.unknown == unknown,
            self.approvals == approvals
        {
            return items
        }
        let new = make()
        (tools, self.parts, self.unknown, self.approvals, items) = (message.tools, parts, unknown, approvals, new)
        return new
    }
}

/// Makes the rows of whole turns.
struct ChatRowBuilder {
    /// The calls that wait for the person.
    var approvals: Set<String> = []
    var unknown: [ChatUnknownEvent] = []
    /// The time at which the newest turn began, while it runs.
    var runningSince: Date?
    /// How the newest turn ended, when the client saw it.
    var ending: ChatEnding?
    /// The model changes by the place of their message in `messages`.
    var modelChanges: [Int: ChatModelChange] = [:]
    /// Keeps the work of the newest reply from one event to the next one.
    var memo: ChatWorkMemo?

    /// `messages` begin with a turn. `isNewest` says that they end with the chat's newest one.
    func rows(_ messages: [ChatMessage], keys: [String], isNewest: Bool) -> [ChatRow] {
        var rows: [ChatRow] = []
        for (index, message) in messages.enumerated() {
            let key = keys[index]
            let isLast = isNewest && index == messages.count - 1
            func add(_ name: String, _ content: ChatRow.Content) {
                var row = ChatRow(id: "\(key)/\(name)", content: content)
                if case .answer = content { row.messageID = message.id }
                rows.append(row)
            }
            if let compaction = message.compaction { add("compaction", .compaction(compaction)) }
            if message.role == .user {
                if let change = modelChanges[index] { add("model", .modelChange(change)) }
                if !message.isHidden { add("user", .user(message)) }
            } else {
                addReply(message, isRunning: isLast && runningSince != nil, at: index, add)
            }
            guard index == messages.count - 1 || messages[index + 1].startsTurn else { continue }
            if isLast, let runningSince {
                add("working", .working(since: runningSince))
            } else if let ending = isLast ? ending ?? Self.ending(message) : Self.ending(message) {
                add("ending", .ending(ending))
            }
        }
        return rows
    }

    /// How a stored turn ended, from its last message; nil for a whole answer.
    static func ending(_ message: ChatMessage) -> ChatEnding? {
        guard message.role == .assistant else { return message.isHidden ? nil : .unanswered }
        return message.isWhole ? nil : .cut
    }

    private func addReply(
        _ message: ChatMessage, isRunning: Bool, at index: Int, _ add: (String, ChatRow.Content) -> Void
    ) {
        if !message.startSteps.isEmpty { add("steps", .startSteps(message.startSteps)) }
        let unknown = unknown.filter { $0.message == index }
        let make = { items(message, unknown: unknown) }
        let items = isRunning ? memo?.items(message, unknown, approvals, make) ?? make() : make()
        if !items.isEmpty {
            let seconds = message.stats?.durationMs.map { Double($0) / 1000 }
            add("work", .work(ChatWork(items: items, isRunning: isRunning, seconds: seconds)))
        }
        if let plan = message.plan { add("plan", .plan(plan)) }
        if let todos = message.todos, !todos.steps.isEmpty { add("todos", .todos(todos)) }
        for (index, notice) in message.notices.enumerated() { add("notice-\(index)", .notice(notice)) }
        if !message.text.isEmpty { add("answer", .answer(message.text)) }
    }

    /// The parts of the work in the order in which they began.
    private func items(_ message: ChatMessage, unknown: [ChatUnknownEvent]) -> [ChatWork.Item] {
        var items: [ChatWork.Item] = []
        let ids = Set(message.tools.map(\.id))
        var children: [String: [ChatToolCall]] = [:]
        for call in message.tools { if let parent = call.parentID { children[parent, default: []].append(call) } }
        func row(_ call: ChatToolCall) -> ChatToolRow {
            // Taken out first, so that a parent that names itself ends.
            let own = children.removeValue(forKey: call.id) ?? []
            return ChatToolRow(call: call, awaitsApproval: approvals.contains(call.id), children: own.map(row))
        }
        // By their place, so that a long turn needs one pass.
        var parts: [Int: [ChatWork.Item]] = [:]
        func add(_ item: ChatWork.Item, after count: Int) {
            parts[min(max(count, 0), message.tools.count), default: []].append(item)
        }
        for (index, part) in message.thinking.enumerated() where !part.text.isEmpty {
            add(.thinking(index: index, part), after: part.afterTools)
        }
        for (index, part) in message.narration.enumerated() {
            add(.narration(index: index, part), after: part.afterTools)
        }
        for event in unknown { add(.unknown(name: event.name), after: event.afterTools) }
        for (index, call) in message.tools.enumerated() {
            items += parts[index] ?? []
            if call.parentID.map({ ids.contains($0) && $0 != call.id }) != true { items.append(.tool(row(call))) }
        }
        items += parts[message.tools.count] ?? []
        return items
    }
}
