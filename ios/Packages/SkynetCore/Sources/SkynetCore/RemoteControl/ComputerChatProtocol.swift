import Foundation

// The chat commands and messages of `contracts/remote-control/protocol.schema.json`.

/// Writes the commands of one chat.
public struct ComputerChatEncoder: ComputerChatEncoding {
    private struct Follow: Encodable {
        let log_id: String
        let after: String?
    }

    private struct Text: Encodable {
        var client_turn_id: String?
        let text: String
        let media_ids: [String]?

        init(_ text: ComputerChatText, isNewTurn: Bool) {
            client_turn_id = isNewTurn ? UUID().uuidString.lowercased() : nil
            self.text = text.text
            media_ids = text.mediaIDs.isEmpty ? nil : text.mediaIDs
        }
    }

    private struct Answers: Encodable {
        struct Answer: Encodable {
            let question_id: String
            let values: [String]
        }

        let answers: [Answer]
        let skipped: Bool
    }

    // The computer counts Unicode code points.
    private static let maxTextLength = 100_000
    private static let maxAnswerLength = 20_000

    public let topic: String

    public init(chatID: String) { topic = chatID }

    /// An event id is `<log id>:<number>`. For a log that the computer does not know, it sends a snapshot.
    public func follow(after lastEventID: String?) throws -> RemoteCommand {
        let logID = lastEventID.flatMap { id in id.lastIndex(of: ":").map { String(id[..<$0]) } }
        return try RemoteCommand(
            .chatsFollow, chatID: topic,
            body: Follow(log_id: logID ?? "none", after: logID == nil ? nil : lastEventID))
    }

    /// - Throws: `tooLarge` for a text that the computer does not take.
    public func command(for action: ComputerChatAction) throws -> RemoteCommand {
        switch action {
        case .send(let text), .steer(let text, _), .queue(let text):
            guard text.text.unicodeScalars.count <= Self.maxTextLength else { throw RemoteControlError.tooLarge }
        default: break
        }
        return switch action {
        case .send(let text):
            try RemoteCommand(.chatsSend, chatID: topic, body: Text(text, isNewTurn: true))
        case .steer(let text, let turnID):
            try RemoteCommand(.chatsSteer, chatID: topic, turnID: turnID, body: Text(text, isNewTurn: false))
        case .queue(let text):
            try RemoteCommand(.chatsQueue, chatID: topic, body: Text(text, isNewTurn: true))
        case .takeBack(let messageID):
            try RemoteCommand(.chatsTakeBack, chatID: topic, body: ["queued_message_id": messageID])
        case .resumeQueue:
            try RemoteCommand(.chatsResumeQueue, chatID: topic)
        case .stop(let turnID):
            try RemoteCommand(.chatsStop, chatID: topic, turnID: turnID)
        case .compact:
            try RemoteCommand(.chatsCompact, chatID: topic)
        case .approve(let approval):
            try approve(approval)
        case .deny(let approval):
            try RemoteCommand(.chatsDeny, chatID: topic, turnID: approval.turnID, callID: approval.id)
        case .answer(let question, let values):
            try answer(question, values)
        case .skip(let question):
            try skip(question)
        }
    }

    private func answer(_ question: ComputerChatQuestion, _ values: [String: [String]]) throws -> RemoteCommand {
        guard question.canBeAnswered else { throw RemoteControlError.tooLargeToShow }
        guard !question.isConfirmation || values == question.acceptance else { throw RemoteControlError.requestChanged }
        guard values.values.joined().allSatisfy({ $0.unicodeScalars.count <= Self.maxAnswerLength }) else {
            throw RemoteControlError.tooLarge
        }
        return try RemoteCommand(
            .chatsAnswer, chatID: topic, turnID: question.turnID, callID: question.id,
            body: Answers(
                answers: question.items.compactMap { item in
                    values[item.id].map { .init(question_id: item.id, values: $0) }
                }, skipped: false))
    }

    private func skip(_ question: ComputerChatQuestion) throws -> RemoteCommand {
        guard question.isSkippable else { throw RemoteControlError.requestChanged }
        return try RemoteCommand(
            .chatsAnswer, chatID: topic, turnID: question.turnID, callID: question.id,
            body: Answers(answers: [], skipped: true))
    }

    private func approve(_ approval: ComputerChatApproval) throws -> RemoteCommand {
        guard let request = approval.request else { throw RemoteControlError.tooLargeToShow }
        return try .approve(request, chatID: topic)
    }
}

/// Reads the snapshot and the events of one chat.
public struct ComputerChatReducer: ComputerChatReducing {
    private struct Snapshot: Decodable {
        struct Chat: Decodable {
            let chat_id, title: String
            let folder_id, folder_path, model: String?
        }
        struct Message: Decodable { let message_id, data: String }
        struct Turn: Decodable {
            let turn_id, data: String
            let started_at: Double
        }
        struct Ended: Decodable { let turn_id: String }

        let chat: Chat
        let messages: [Message]
        let approvals: [RemoteApproval]
        let questions: [Question]
        let queue: RemoteQueue
        let permission_mode: String
        let plan_mode, fast: Bool
        let effort: String?
        let turn: Turn?
        /// The last turn, when it was lost in a restart of the app on the computer.
        let ended: Ended?
        let has_older: Bool
    }

    private struct Question: Decodable {
        struct Item: Decodable {
            struct Option: Decodable { let label, description: String }

            let question_id, question, header, link: String
            let options: [Option]
            let multi_select, optional, skippable, confirm: Bool
        }

        let turn_id, call_id: String
        let questions: [Item]
        let subagent: RemoteSubagent?
    }

    /// The events of the turn that runs, from its start.
    private struct Turn: Decodable {
        let events: [ChatJSON]
        let cut: Bool?
    }

    private struct Event: Decodable {
        let type: String
        let data: String?
        let approval: RemoteApproval?
        let question: Question?
        let queue: RemoteQueue?
        let call_id, device: String?
        let expired: Bool?
    }

    public private(set) var transcript = ChatTranscript()
    public private(set) var status = ComputerChatStatus(mode: .supervised)

    public init() {}

    public mutating func load(_ snapshot: Data) throws {
        let snapshot = try JSONDecoder().decode(Snapshot.self, from: snapshot)
        guard let mode = ComputerChatMode(name: snapshot.permission_mode) else { throw RelayFailure.badEvent }
        let messages = try snapshot.messages.map(Self.message)
        var isCut = messages.contains { $0.object?["cut"] == .bool(true) }
        var transcript = ChatTranscript(
            conversationID: snapshot.chat.chat_id, title: snapshot.chat.title, messages: ChatPage.messages(messages))
        if let turn = snapshot.turn {
            transcript.startTurn()
            let turn = try JSONDecoder().decode(Turn.self, from: Data(turn.data.utf8))
            for event in turn.events { try Self.apply(event, to: &transcript) }
            isCut = isCut || turn.cut == true
        } else if snapshot.ended != nil {
            // The same end as for a turn that the end of a server cuts.
            transcript.startTurn()
            transcript.stop()
        }
        self.transcript = transcript
        status = ComputerChatStatus(
            mode: mode,
            settings: .init(
                model: snapshot.chat.model, effort: snapshot.effort, isFast: snapshot.fast,
                isPlanning: snapshot.plan_mode),
            folderID: snapshot.chat.folder_id, folderPath: snapshot.chat.folder_path, title: snapshot.chat.title,
            turnID: snapshot.turn?.turn_id,
            turnStartedAt: snapshot.turn.map { Date(timeIntervalSince1970: $0.started_at / 1000) },
            approvals: snapshot.approvals.map(ComputerChatApproval.init),
            questions: snapshot.questions.map(Self.question), queue: Self.queue(snapshot.queue),
            isQueueHeld: snapshot.queue.held, answeredBy: status.answeredBy, hasOlder: snapshot.has_older,
            isCut: isCut, workChanges: status.workChanges + 1)
    }

    /// The computer sends a snapshot in place of events that are missing, so an event always continues
    /// the present state.
    public mutating func apply(id: String?, _ event: Data) throws {
        let event = try JSONDecoder().decode(Event.self, from: event)
        switch event.type {
        case "chat.event":
            guard let data = event.data else { throw RelayFailure.badEvent }
            switch try Self.apply(try Self.json(data), to: &transcript) {
            case .toolStart, .toolEnd, .backgroundEnd: status.workChanges += 1
            default: break
            }
        case "chat.approval":
            guard let approval = event.approval.map(ComputerChatApproval.init) else { throw RelayFailure.badEvent }
            if let index = status.approvals.firstIndex(where: { $0.id == approval.id }) {
                status.approvals[index] = approval
            } else {
                status.approvals.append(approval)
            }
        case "chat.question":
            guard let question = event.question.map(Self.question) else { throw RelayFailure.badEvent }
            if let index = status.questions.firstIndex(where: { $0.id == question.id }) {
                status.questions[index] = question
            } else {
                status.questions.append(question)
            }
        case "chat.answered":
            guard let id = event.call_id else { throw RelayFailure.badEvent }
            status.approvals.removeAll { $0.id == id }
            status.questions.removeAll { $0.id == id }
            if event.expired != true, let device = event.device { status.answeredBy[id] = device }
        case "chat.queue":
            guard let queue = event.queue else { throw RelayFailure.badEvent }
            status.queue = Self.queue(queue)
            status.isQueueHeld = queue.held
        case "chat.removed":
            // The next follow gets the reason, and the chat ends with it.
            throw RelayFailure.badEvent
        default:
            // A newer computer can send more types.
            break
        }
    }

    /// The id of a message is in the snapshot when the message itself does not have it.
    private static func message(_ message: Snapshot.Message) throws -> ChatJSON {
        guard case .object(var fields) = try json(message.data) else { throw RelayFailure.badEvent }
        if fields["id"]?.int == nil, let id = Int64(message.message_id) { fields["id"] = .integer(id) }
        return .object(fields)
    }

    private static func json(_ text: String) throws -> ChatJSON {
        try JSONDecoder().decode(ChatJSON.self, from: Data(text.utf8))
    }

    @discardableResult
    private static func apply(_ event: ChatJSON, to transcript: inout ChatTranscript) throws -> ChatEvent {
        guard let name = event.object?["event"]?.string, let data = event.object?["data"],
            let frame = ChatFrame(
                id: nil, event: name, data: String(decoding: try JSONEncoder().encode(data), as: UTF8.self))
        else { throw RelayFailure.badEvent }
        let event = frame.event
        transcript.apply(event)
        return event
    }

    private static func question(_ question: Question) -> ComputerChatQuestion {
        ComputerChatQuestion(
            id: question.call_id, turnID: question.turn_id,
            items: question.questions.map { item in
                .init(
                    id: item.question_id, text: item.question,
                    options: item.options.map { .init(label: $0.label, details: $0.description) },
                    allowsSeveral: item.multi_select, isOptional: item.optional, header: item.header, link: item.link,
                    isSkippable: item.skippable, isConfirmation: item.confirm)
            },
            subagent: question.subagent.map { $0.name.isEmpty ? $0.id : $0.name })
    }

    private static func queue(_ queue: RemoteQueue) -> [ComputerChatQueuedMessage] {
        queue.messages.map { ComputerChatQueuedMessage(id: $0.id, text: $0.text, mediaNames: $0.mediaNames) }
    }
}

extension ComputerChatApproval {
    public init(_ request: RemoteApproval) {
        self.init(
            id: request.callID, turnID: request.turnID, kind: Kind(rawValue: request.kind) ?? .other,
            tool: request.tool, command: request.canBeShown ? request.arguments : nil, folder: request.folderID,
            folderName: request.folderName, title: request.title, detail: request.detail, reason: request.reason,
            choices: request.choices, sessionWarning: request.sessionWarning,
            sessionReach: request.sessionReach.flatMap(Reach.init),
            subagent: request.subagent.map { $0.name.isEmpty ? $0.id : $0.name }, request: request)
    }
}

extension ComputerPolicy {
    public init(_ limits: RemoteLimits) {
        func groups(_ isIn: (String) -> Bool) -> Set<ComputerCommandGroup> {
            Set(limits.groups.filter { isIn($0.state) }.compactMap { ComputerCommandGroup(rawValue: $0.group) })
        }
        self.init(
            // An unknown mode is one that this version cannot explain, so only the narrowest one is safe.
            highestMode: ComputerChatMode(name: limits.highestMode) ?? .supervised,
            supportedGroups: groups { $0 != "not_built" }, allowedGroups: groups { $0 == "allowed" },
            folders: limits.folders.map { Folder(id: $0.id, name: $0.name) },
            allowsSessionApproval: limits.sessionApproval)
    }
}
