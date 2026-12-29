import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// Everything that a phone can ask. The Python table in `protocol.py` is the
/// source, and a test compares the two. The bodies are in `protocol.schema.json`.
public enum RemoteCommandType: String, Sendable, CaseIterable {
    case commandStatus = "command.status"
    case chatsList = "chats.list"
    case chatsFollowList = "chats.follow_list"
    case chatsOpen = "chats.open"
    case chatsFollow = "chats.follow"
    case chatsSend = "chats.send"
    case chatsQueue = "chats.queue"
    case chatsEditQueued = "chats.edit_queued"
    case chatsSendQueued = "chats.send_queued"
    case chatsResumeQueue = "chats.resume_queue"
    case chatsSteer = "chats.steer"
    case chatsTakeBack = "chats.take_back"
    case chatsStop = "chats.stop"
    case chatsApprove = "chats.approve"
    case chatsDeny = "chats.deny"
    case chatsAnswer = "chats.answer"
    case chatsCompact = "chats.compact"
    case limitsRead = "limits.read"
    case newChatCapabilities = "new_chat.capabilities"
    case newChatStart = "new_chat.start"
    case controlsRead = "controls.read"
    case controlsModel = "controls.model"
    case controlsEffort = "controls.effort"
    case controlsFast = "controls.fast"
    case controlsPermissionMode = "controls.permission_mode"
    case controlsPlanMode = "controls.plan_mode"
    case controlsAnswerPlan = "controls.answer_plan"
    case controlsApproveSession = "controls.approve_session"
    case changesList = "changes.list"
    case changesDiff = "changes.diff"
    case tasksList = "tasks.list"
    case tasksStop = "tasks.stop"
    case attachmentsBegin = "attachments.begin"
    case attachmentsPart = "attachments.part"
    case attachmentsEnd = "attachments.end"
    case attachmentsCancel = "attachments.cancel"
    case terminalList = "terminal.list"
    case terminalOpen = "terminal.open"
    case terminalFollow = "terminal.follow"
    case terminalInput = "terminal.input"
    case terminalResize = "terminal.resize"
    case terminalEnd = "terminal.end"
    case filesList = "files.list"
    case filesSearch = "files.search"
    case filesRead = "files.read"
    case gitStatus = "git.status"
    case gitDiff = "git.diff"
    case gitBranches = "git.branches"
    case gitMakeBranch = "git.make_branch"
    case gitSwitch = "git.switch"
    case gitCommit = "git.commit"
    case gitPull = "git.pull"
    case gitPush = "git.push"
    case gitOpenPullRequest = "git.open_pull_request"
    case gitReadPullRequest = "git.read_pull_request"
    case routeAddresses = "route.addresses"

    /// The group whose limit on the computer holds for the command. `command.status` has none and always works.
    public var group: String {
        switch self {
        case .commandStatus: ""
        case .limitsRead: "chats"
        default: String(rawValue.prefix { $0 != "." })
        }
    }

    /// The device key signs these with no question. All others need Face ID or the passcode.
    public var usesDeviceKey: Bool {
        switch self {
        case .commandStatus, .chatsList, .chatsFollowList, .chatsOpen, .chatsFollow, .limitsRead, .newChatCapabilities,
            .routeAddresses, .chatsStop, .chatsDeny, .controlsRead, .tasksStop, .attachmentsCancel, .terminalFollow,
            .terminalInput, .terminalResize, .terminalEnd:
            true
        default: false
        }
    }

    /// These send text of the person to a model, so our server must check the consent first. The
    /// computer refuses them on the direct route. `consent` in the contract has the same list.
    public var needsServer: Bool {
        switch self {
        case .chatsSend, .chatsQueue, .chatsEditQueued, .chatsSendQueued, .chatsResumeQueue, .chatsSteer, .chatsAnswer,
            .chatsCompact, .newChatStart, .controlsAnswerPlan:
            true
        default: false
        }
    }

    enum ID: String, CaseIterable {
        case chat, turn, call
    }

    /// The ids that the computer needs.
    var ids: Set<ID> {
        switch self {
        case .chatsSteer, .chatsStop, .controlsAnswerPlan: [.chat, .turn]
        case .chatsApprove, .chatsDeny, .chatsAnswer, .controlsApproveSession: [.chat, .turn, .call]
        case .chatsList, .chatsFollowList, .limitsRead: []
        default: ["chats", "controls", "changes", "tasks"].contains(group) ? [.chat] : []
        }
    }

    /// The ids that the computer also accepts.
    var optionalIDs: Set<ID> {
        switch self {
        case .chatsSendQueued: [.turn]
        case .terminalOpen: [.chat]
        default: ["attachments", "files", "git"].contains(group) ? [.chat] : []
        }
    }
}

/// One command of the person.
///
/// After a lost answer, ask what became of it with `status(of:)`. Never send a
/// text or another change again without the person.
public struct RemoteCommand: Sendable {
    /// The most bytes of a body in JSON. This is the real limit, also when each text is inside its own limit.
    public static let maxBodyBytes = 188 * 1024
    /// The most raw bytes of a file in one `attachments.part`.
    public static let maxFilePartBytes = 128 * 1024

    public let id: String
    public let type: RemoteCommandType
    let idBytes: Data
    let chatID: String
    public let turnID: String
    let callID: String
    let body: Data
    let feature: String?

    /// - Parameters:
    ///   - body: The fields of the command in `protocol.schema.json`.
    ///   - feature: The feature that a new optional field in the body needs. `RemoteChannel` does not send
    ///     the command to a computer that does not list it.
    /// - Throws: `tooLarge` above `maxBodyBytes`, before anything asks the person. `wrongState` for an
    ///   approval: make it from the request on the screen, with `approve`.
    public init(
        _ type: RemoteCommandType, chatID: String = "", turnID: String = "", callID: String = "",
        body: some Encodable = [String: String](), feature: String? = nil
    ) throws {
        guard type != .chatsApprove, type != .controlsApproveSession else { throw RemoteControlError.wrongState }
        try self.init(
            type, chatID: chatID, turnID: turnID, callID: callID, body: JSONEncoder().encode(body),
            idBytes: Self.newID(), feature: feature)
    }

    /// Asks what became of a command. The result decodes as `RemoteCommandStatus`.
    public static func status(of command: RemoteCommand) throws -> RemoteCommand {
        try RemoteCommand(.commandStatus, body: ["command_id": command.id])
    }

    /// Approves exactly the request that the person reads.
    ///
    /// - Throws: `tooLargeToShow` when the phone does not have the full text. Then
    ///   the screen says "Approve this on your computer".
    public static func approve(
        _ approval: RemoteApproval, chatID: String, forSession: Bool = false
    ) throws -> RemoteCommand {
        guard approval.canBeShown else { throw RemoteControlError.tooLargeToShow }
        return try RemoteCommand(
            forSession ? .controlsApproveSession : .chatsApprove, chatID: chatID, turnID: approval.turnID,
            callID: approval.callID, body: JSONEncoder().encode(["request_hash": approval.hash]), idBytes: newID())
    }

    /// Only tests and a kept text choose the id and the exact body.
    init(
        _ type: RemoteCommandType, chatID: String, turnID: String, callID: String, body: Data, idBytes: Data,
        feature: String? = nil
    ) throws {
        let values: [(RemoteCommandType.ID, String)] = [(.chat, chatID), (.turn, turnID), (.call, callID)]
        let given = Set(values.filter { !$0.1.isEmpty }.map(\.0))
        guard given.isSuperset(of: type.ids), given.isSubset(of: type.ids.union(type.optionalIDs)) else {
            throw RemoteControlError.malformed
        }
        guard body.count <= Self.maxBodyBytes else { throw RemoteControlError.tooLarge }
        self.type = type
        self.idBytes = idBytes
        id = idBytes.base64URL
        self.chatID = chatID
        self.turnID = turnID
        self.callID = callID
        self.body = body
        self.feature = feature
    }

    private static func newID() -> Data {
        SymmetricKey(size: .bits128).withUnsafeBytes { Data($0) }
    }

    /// The bytes that the phone signs.
    func signedBytes(
        version: Int, computerID: String, phoneID: String, sessionID: Data, counter: Int, expiresAt: Int
    ) -> Data {
        var bytes = CanonicalBytes("skynet-remote/message/command")
        bytes.add(version)
        bytes.add(computerID)
        bytes.add(phoneID)
        bytes.add(sessionID)
        bytes.add(counter)
        bytes.add(expiresAt)
        bytes.add(idBytes)
        bytes.add(type.rawValue)
        bytes.add(chatID)
        bytes.add(turnID)
        bytes.add(callID)
        bytes.add(Data(SHA256.hash(data: body)))
        return bytes.data
    }

    /// The head line and the body, as they go into the session.
    func plaintext(counter: Int, expiresAt: Int, signature: Data) -> Data {
        let head = encodeWire(
            "remote.command",
            [
                ("type", .string(type.rawValue)),
                ("command_id", .string(id)),
                ("counter", .integer(counter)),
                ("expires_at", .integer(expiresAt)),
                ("chat_id", .string(chatID)),
                ("turn_id", .string(turnID)),
                ("call_id", .string(callID)),
                ("signature", .string(signature.base64URL)),
            ])
        return Data(head.utf8) + [UInt8(ascii: "\n")] + body
    }
}

/// The phone can keep a text of the person, so that it goes again with the same id and the same body.
/// The computer runs an id one time. No other command can be read back.
extension RemoteCommand: Codable {
    private enum Key: String, CodingKey {
        case type, id, chat, turn, body, feature
    }

    public func encode(to encoder: any Encoder) throws {
        var fields = encoder.container(keyedBy: Key.self)
        try fields.encode(type.rawValue, forKey: .type)
        try fields.encode(idBytes, forKey: .id)
        try fields.encode(chatID, forKey: .chat)
        try fields.encode(turnID, forKey: .turn)
        try fields.encode(body, forKey: .body)
        try fields.encodeIfPresent(feature, forKey: .feature)
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: Key.self)
        let type = RemoteCommandType(rawValue: try fields.decode(String.self, forKey: .type))
        let idBytes = try fields.decode(Data.self, forKey: .id)
        guard let type, [.chatsSend, .chatsSteer, .chatsQueue].contains(type), idBytes.count == 16 else {
            throw RemoteControlError.malformed
        }
        try self.init(
            type, chatID: fields.decode(String.self, forKey: .chat), turnID: fields.decode(String.self, forKey: .turn),
            callID: "", body: fields.decode(Data.self, forKey: .body), idBytes: idBytes,
            feature: fields.decodeIfPresent(String.self, forKey: .feature))
    }
}
