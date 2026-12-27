import Foundation

/// One answer of an approval card.
public enum ChatApprovalChoice: Sendable, Equatable {
    /// Allow this one call.
    case once
    /// Allow the tool for the rest of the chat.
    case forChat
    /// Say no. A note can tell the agent what to do instead.
    case decline
    /// Allow this one call, with a note for the agent.
    case onceWithNote
    /// The auto-review stopped the call, and it stays stopped.
    case keepDenied
    /// The auto-review stopped the call; allow it anyway, one time.
    case approveAnyway

    /// The catalog key of the words. They are the web's.
    public var wordsKey: String {
        let name =
            switch self {
            case .once: "once"
            case .forChat: "for_chat"
            case .decline: "decline"
            case .onceWithNote: "once_with_note"
            case .keepDenied: "keep_denied"
            case .approveAnyway: "approve_anyway"
            }
        return "mobile.composer.approval.\(name)"
    }

    /// An answer that counts for more than this call must be confirmed with a second, separate control.
    public var needsConfirmation: Bool { self == .forChat }
    public var takesNote: Bool { self == .decline || self == .onceWithNote }
    var approves: Bool { self != .decline && self != .keepDenied }
}

/// The approval card: what the agent wants to do, in full, and the person's answer.
public struct ChatApprovalCard: Sendable, Equatable, Identifiable {
    public enum Phase: Sendable, Equatable {
        case open
        /// The person picked an answer that counts for more than this call. `confirmApproval` sends it.
        case confirming(ChatApprovalChoice)
        case sending(ChatApprovalChoice)
        /// The server has the answer. The turn did not take it yet.
        case sent(ChatApprovalChoice)
        /// The answer did not arrive, or nobody knows. The person can answer again.
        case failed(ChatFailure)
        case closed(Outcome)
    }

    public enum Outcome: Sendable, Equatable {
        case answered(approved: Bool)
        case answeredElsewhere(approved: Bool)
        /// Nobody answered in time.
        case expired
        /// The turn, or the subagent that asked, ended before an answer.
        case turnEnded
    }

    /// One argument of the call. `path` has more than one name for a part of a list or of an object.
    public struct Field: Sendable, Equatable {
        public var path: [String]
        public var text: String
    }

    /// The most characters of a note that the server keeps.
    public static let longestNote = 500

    public let approval: ChatApproval
    /// The turn asked before this phone joined it, so the question is no news.
    public let isOld: Bool
    public internal(set) var phase = Phase.open
    /// The answers that this phone sent, also the ones that seemed to fail.
    var attempts: Set<Bool> = []
    /// The newest answer that this phone sent.
    var answer: Bool?
    /// The server does not know the question any more. The turn's event can still say how it ended.
    var isForgotten = false

    public var id: String { approval.id }

    init(_ approval: ChatApproval, isOld: Bool = false) {
        self.approval = approval
        self.isOld = isOld
    }

    /// The agent asks for a secret value. The phone cannot save one, so here the person can only say no.
    public var needsComputer: Bool { approval.tool == "request_secret" }

    /// The answers that the server takes, in the web's order. `cancel` is only for command line agents.
    public var choices: [ChatApprovalChoice] {
        if needsComputer { return [.decline] }
        if approval.autoReviewDenied { return [.keepDenied, .approveAnyway] }
        var choices: [ChatApprovalChoice] = [.once]
        if approval.chatRule, !approval.onceOnly { choices.append(.forChat) }
        choices.append(.decline)
        if approval.takesComment { choices.append(.onceWithNote) }
        return choices
    }

    /// The whole command, script or detail, with the hidden characters written as codes. It is never cut.
    public var text: String? {
        (approval.detail ?? shownArgument.flatMap { approval.arguments[$0]?.string }).map(\.visible)
    }

    /// Every argument that `text` does not show, exactly as the tool gets it.
    public var fields: [Field] {
        // A pull request's own details show all of it.
        guard approval.pullRequest == nil else { return [] }
        var fields: [Field] = []
        for name in approval.arguments.keys.sorted() where approval.detail != nil || name != shownArgument {
            addFields(approval.arguments[name]!, [name], &fields)
        }
        return fields
    }

    /// The server cut the diff of the pull request, so the person does not see all of it here.
    public var isCutByServer: Bool { approval.pullRequest?["truncated"]?.bool ?? false }

    /// The command runs outside the command sandbox.
    public var isUnsandboxed: Bool {
        switch approval.arguments["unsandboxed"] {
        case nil, .null, .bool(false): false
        // The server also reads a text such as "true" as a yes.
        default: approval.tool == "exec_command"
        }
    }

    private var shownArgument: String? {
        let name = approval.tool == "exec_command" ? "cmd" : approval.tool == "run_code" ? "code" : nil
        guard let name, let text = approval.arguments[name]?.string, !text.isEmpty else { return nil }
        return name
    }

    private func addFields(_ value: ChatJSON, _ path: [String], _ fields: inout [Field]) {
        switch value {
        case let .object(object) where !object.isEmpty:
            for name in object.keys.sorted() { addFields(object[name]!, path + [name], &fields) }
        case let .array(list) where !list.isEmpty:
            for (index, item) in list.enumerated() { addFields(item, path + ["\(index)"], &fields) }
        default:
            fields.append(Field(path: path.map(\.visible), text: leaf(value, path)))
        }
    }

    private func leaf(_ value: ChatJSON, _ path: [String]) -> String {
        switch value {
        case let .string(text): return text.exact
        case .integer, .number:
            let pointer = path.map {
                "/" + $0.replacingOccurrences(of: "~", with: "~0").replacingOccurrences(of: "/", with: "~1")
            }.joined()
            if let exact = approval.exactNumbers[pointer] { return exact }
            if case let .integer(number) = value { return "\(number)" }
            return value.double.map { "\($0)" } ?? ""
        case let .bool(value): return "\(value)"
        case .null: return "null"
        case .array: return "[]"
        case .object: return "{}"
        }
    }
}

extension Unicode.Scalar {
    /// A reader cannot see it, or it changes the order of the text around it. The rule is the web's `UNSEEN`.
    fileprivate var isUnseen: Bool {
        if self == " " || self == "\n" || self == "\t" { return false }
        switch properties.generalCategory {
        case .control, .format, .surrogate, .privateUse, .unassigned, .lineSeparator, .paragraphSeparator,
            .spaceSeparator:
            return true
        default:
            return properties.isDefaultIgnorableCodePoint
                || [0x2800, 0x13441, 0x13442, 0x16fe4, 0x1d159].contains(value)
        }
    }

    fileprivate var code: String {
        let hex = String(value, radix: 16)
        let length = value < 0x10000 ? 4 : 8
        return (length == 4 ? "\\u" : "\\U") + String(repeating: "0", count: length - hex.count) + hex
    }
}

extension String {
    /// The text with each hidden character as its code. A backslash that could start such a code is doubled, so a
    /// text that only looks like a code is not taken for the character.
    var visible: String {
        let scalars = Array(unicodeScalars)
        var result = String.UnicodeScalarView()
        var index = 0
        while index < scalars.count {
            let scalar = scalars[index]
            guard scalar == "\\" else {
                let shown = scalar.isUnseen ? scalar.code : String(scalar)
                result.append(contentsOf: shown.unicodeScalars)
                index += 1
                continue
            }
            let end = scalars[index...].firstIndex { $0 != "\\" } ?? scalars.count
            let isCode = end < scalars.count && (scalars[end].isUnseen || Self.startsCode(scalars[end...]))
            result.append(contentsOf: Array(repeating: scalar, count: (end - index) * (isCode ? 2 : 1)))
            index = end
        }
        return String(result)
    }

    private static func startsCode(_ scalars: ArraySlice<Unicode.Scalar>) -> Bool {
        let length = scalars.first == "u" ? 4 : scalars.first == "U" ? 8 : 0
        let digits = scalars.dropFirst().prefix(length)
        return length > 0 && digits.count == length && digits.allSatisfy { $0.isASCII && $0.properties.isHexDigit }
    }

    /// The text in full; in quotes when it is empty, has blank ends or reads as another kind of value.
    fileprivate var exact: String {
        let readsAsOther =
            #"^(?:true|false|null|-?\d[\d.eE+-]*|\[\]|\{\}|"[\s\S]*")$"#
        let isPlain =
            !isEmpty && trimmingCharacters(in: .whitespacesAndNewlines) == self
            && range(of: readsAsOther, options: .regularExpression) == nil
        return isPlain ? visible : "\"\(visible)\""
    }
}
