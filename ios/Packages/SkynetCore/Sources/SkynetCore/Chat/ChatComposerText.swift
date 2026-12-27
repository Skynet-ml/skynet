import Foundation

// Which text of the app's catalog says what the composer and its cards show. The view reads the text.

private let prefix = "mobile.composer."

/// A text of the catalog, with the value that it takes.
public struct ChatPhrase: Sendable, Equatable {
    public let key: String
    public let argument: String?

    init(_ key: String, _ argument: Int? = nil) {
        self.key = key
        self.argument = argument.map(String.init)
    }

    init(_ key: String, name: String) {
        self.key = key
        argument = name
    }
}

extension ChatComposer.Action {
    /// What the main button says to VoiceOver.
    public var textKey: String {
        switch self {
        case .send, .none: "\(prefix)send"
        case .check: "\(prefix)check"
        case .steer: "\(prefix)steer"
        case .stop: "\(prefix)stop"
        case .busy: "mobile.common.loading"
        }
    }
}

extension ChatComposer.Reason {
    /// Nil when the page shows the reason already.
    public var phrase: ChatPhrase? {
        switch self {
        case .empty, .noChat, .notConfirmed: nil
        case .uploading: ChatPhrase("\(prefix)reason.uploading")
        case .failedFile: ChatPhrase("\(prefix)reason.failed_file")
        case .filesDuringTurn: ChatPhrase("\(prefix)reason.files_during_turn")
        case .compacting: ChatPhrase("\(prefix)reason.compacting")
        case .turnOfAnotherDevice: ChatPhrase("\(prefix)reason.other_device")
        case let .tooLong(limit): ChatPhrase("\(prefix)reason.too_long", limit)
        case let .keyDeleted(name): ChatPhrase("\(prefix)reason.key_deleted", name: name)
        case let .keyIsOff(name): ChatPhrase("\(prefix)reason.key_off", name: name)
        case let .keyNotWorking(name): ChatPhrase("\(prefix)reason.key_not_working", name: name)
        }
    }
}

extension ChatComposer.Notice {
    public var phrase: ChatPhrase {
        switch self {
        case .notConfirmed: ChatPhrase("\(prefix)notice.not_confirmed")
        case .notFound: ChatPhrase("\(prefix)notice.not_found")
        case .notSent: ChatPhrase("\(prefix)notice.not_sent")
        case .emptyBalance: ChatPhrase(MoneyNotice.balanceTooLow.rawValue)
        case .newerMessages: ChatPhrase("\(prefix)notice.newer")
        case let .refused(failure): ChatPhrase(failure.textKey)
        case let .keyRefused(name): ChatPhrase("\(prefix)notice.key_refused", name: name)
        case let .modelNotOnKey(name): ChatPhrase("\(prefix)notice.model_not_on_key", name: name)
        case let .keepsModel(name?): ChatPhrase("\(prefix)notice.keeps_key", name: name)
        case let .blocked(reason): reason.phrase ?? ChatPhrase("\(prefix)notice.not_sent")
        case .keepsModel(nil): ChatPhrase("\(prefix)notice.keeps_credit")
        case let .keyTurnFailed(name): ChatPhrase("\(prefix)notice.key_turn_failed", name: name)
        case .sentBefore: ChatPhrase("\(prefix)notice.sent_before")
        case .stopFailed: ChatPhrase("\(prefix)notice.stop_failed")
        case .takeBackFailed: ChatPhrase("\(prefix)notice.take_back_failed")
        case .takeBackNotSure: ChatPhrase("\(prefix)notice.take_back_unsure")
        case .alreadyRead: ChatPhrase("\(prefix)notice.already_read")
        case .messagesReturned(true): ChatPhrase("\(prefix)notice.returned")
        case .messagesReturned(false): ChatPhrase("\(prefix)notice.returned_unsure")
        case let .tooManyFiles(limit): ChatPhrase("\(prefix)notice.too_many_files", limit)
        case .filesNotSeen: ChatPhrase("\(prefix)notice.files_not_seen")
        case .nothingToCompact: ChatPhrase("\(prefix)notice.nothing_to_compact")
        case .compactFailed: ChatPhrase("\(prefix)notice.compact_failed")
        case let .noteTooLong(limit): ChatPhrase("\(prefix)notice.note_too_long", limit)
        }
    }
}

extension ChatComposer.Notice {
    /// Names the key only when the refusal is about it. Nil for each other refusal, such as a busy chat.
    init?(refusal failure: ChatFailure, key: String?) {
        guard let key, case let .refused(status, code) = failure else { return nil }
        switch (status, code) {
        // The refusal of a stream has no code. The app's own send gets 400 and 422 only for its key and model.
        case (422, nil), (_, "models.unknown_model"), (_, "billing.byok_model_not_served"): self = .modelNotOnKey(key)
        case (400, nil): self = .keyRefused(key)
        case let (_, code?) where code.hasPrefix("billing.byok_"): self = .keyRefused(key)
        default: return nil
        }
    }

    /// The app must read the keys again: another device can have changed one.
    public var isAboutKey: Bool {
        switch self {
        case .keyRefused, .modelNotOnKey, .keyTurnFailed: true
        default: false
        }
    }
}

extension ChatComposer {
    /// What "send again" can cause. The view shows it beside the control, and only while the control is there.
    public var sendAgainTextKey: String? {
        guard canSendAgain else { return nil }
        return action == .check ? "\(prefix)again.new_chat" : "\(prefix)again.steer"
    }

    /// The notice to show. The words beside "send again" say the same as these two and more.
    public var shownNotice: Notice? {
        switch state.notice {
        case .notConfirmed, .notFound: canSendAgain ? nil : state.notice
        default: state.notice
        }
    }
}

extension ChatDraftFile {
    /// Nil for a file that is ready.
    public var phrase: ChatPhrase? {
        switch status {
        case .ready: nil
        case .uploading: ChatPhrase("\(prefix)file.uploading")
        case let .failed(.tooLarge(limit)): ChatPhrase("\(prefix)file.too_large", limit / 1024 / 1024)
        case .failed(.unsupported): ChatPhrase("\(prefix)file.unsupported")
        case .failed(.storageFull): ChatPhrase("\(prefix)file.storage_full")
        case .failed(.failed): ChatPhrase("\(prefix)file.failed")
        }
    }
}

extension ChatApprovalCard {
    /// What the agent asks for. Nil for a tool that the app has no words for: `approval.tool` then names it.
    public var titleKey: String? {
        if approval.title != nil { return nil }
        let name: String? =
            switch approval.tool {
            case "exec_command": "command"
            case "run_code": "code"
            case "open_draft_pull_request": "pull_request"
            case "allow_network_host": "network_host"
            case "request_secret": "secret"
            case "launch_optimization": "launch"
            default:
                switch approval.kind {
                case "command", "file_change", "file_read", "mcp_tool": approval.kind
                case nil: nil
                default: "other"
                }
            }
        return name.map { "\(prefix)approval.title.\($0)" }
    }

    /// What the person must know before a yes.
    public var warningKeys: [String] {
        var keys: [String] = []
        if approval.autoReviewDenied { keys.append("auto_denied") }
        if needsComputer { keys.append("secret_on_computer") }
        if isUnsandboxed { keys.append("unsandboxed") }
        if approval.tool == "open_draft_pull_request" { keys.append("push_runs_ci") }
        if isCutByServer { keys.append("cut") }
        return keys.map { "\(prefix)approval.\($0)" }
    }

    /// One part of a pull request, in the web's order.
    public struct PullPart: Sendable, Equatable {
        public let textKey: String
        public let text: String
    }

    /// The server writes the hidden characters of these texts as codes.
    public var pullParts: [PullPart] {
        guard let pull = approval.pullRequest else { return [] }
        let files = (pull["files"]?.array ?? []).compactMap { file -> String? in
            guard let file = file.object, let path = file["path"]?.string else { return nil }
            return [file["change"]?.string, file["note"]?.string, path].compactMap { $0 }.joined(separator: " ")
        }
        let parts: [(String, String?)] = [
            ("repository", pull["repository"]?.string), ("branch", pull["branch"]?.string),
            ("base", pull["base"]?.string), ("files", files.joined(separator: "\n")),
            ("title", pull["title"]?.string), ("body", pull["body"]?.string), ("diff", pull["diff"]?.string),
        ]
        return parts.compactMap { name, text in
            guard let text, !text.isEmpty else { return nil }
            return PullPart(textKey: "\(prefix)approval.pull.\(name)", text: text)
        }
    }

    /// How the question went; nil while the person can answer.
    public var phaseTextKey: String? {
        switch phase {
        case .open, .sending: nil
        case .confirming: "\(prefix)approval.confirm_for_chat"
        case .sent: "\(prefix)approval.sent"
        case .failed: "\(prefix)approval.failed"
        case .closed(.answered(true)): "\(prefix)approval.end.approved"
        case .closed(.answered(false)): "\(prefix)approval.end.declined"
        case .closed(.answeredElsewhere(true)): "\(prefix)approval.end.approved_elsewhere"
        case .closed(.answeredElsewhere(false)): "\(prefix)approval.end.declined_elsewhere"
        case .closed(.expired): "\(prefix)approval.end.expired"
        case .closed(.turnEnded): "\(prefix)approval.end.turn_ended"
        }
    }

    /// Whether the person can pick an answer now.
    public var takesAnswer: Bool {
        switch phase {
        case .open, .failed: true
        case .confirming, .sending, .sent, .closed: false
        }
    }
}

extension ChatModelChoice {
    /// Nil for a level that the app has no word for.
    public static func effortKey(_ level: String) -> String? {
        ["none", "minimal", "low", "medium", "high", "xhigh", "max"].contains(level)
            ? "\(prefix)effort.\(level)" : nil
    }
}

/// A long text in parts for a list, so that all of it shows and no single view gets too large. Joined with a line
/// end, the parts are the text again.
public func chatTextParts(_ text: String, longest: Int = 2000) -> [String] {
    var parts: [String] = []
    var part = ""
    var length = 0
    var isEmpty = true
    for line in text.split(separator: "\n", omittingEmptySubsequences: false) {
        if !isEmpty, length + line.utf8.count > longest {
            parts.append(part)
            (part, length, isEmpty) = ("", 0, true)
        }
        part += (isEmpty ? "" : "\n") + line
        length += line.utf8.count + 1
        isEmpty = false
    }
    return parts + [part]
}

extension ChatMessage {
    /// The text of a message of the person without the blocks of its files, which the row names on their own.
    public var shownText: String {
        guard hasFileBlocks else { return text }
        return text.replacing(Self.fileBlock, with: "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The stored files, then each file that only a block in the text names. Messages from before the server stored
    /// the files have such blocks.
    var shownFiles: [ChatToolMedia] {
        guard hasFileBlocks else { return media }
        // The writer of a block cleans the name in this way.
        func clean(_ name: String?) -> String? { name?.replacing(#/["<>\r\n]/#, with: "_") }
        var rest = media
        let onlyInText = text.matches(of: Self.fileBlock).compactMap { block -> ChatToolMedia? in
            let (name, card) = (String(block.name), block.card.map(String.init))
            let stored =
                rest.firstIndex { $0.card != nil && $0.card == card }
                ?? rest.firstIndex { $0.card == nil && clean($0.name) == name }
            guard let stored else { return ChatToolMedia(documentName: name) }
            rest.remove(at: stored)
            return nil
        }
        return media + onlyInText
    }

    private var hasFileBlocks: Bool { role == .user && text.contains("<attached_file name=") }

    /// As on the web, in `pasted-text.ts`. A block of an old message has no id.
    private static var fileBlock: Regex<(Substring, name: Substring, card: Substring?)> {
        #/<attached_file name="(?<name>[^"]*)"(?: id="(?<card>[^"]*)")?>\n?[\s\S]*?\n?</attached_file>\n*/#
    }
}
