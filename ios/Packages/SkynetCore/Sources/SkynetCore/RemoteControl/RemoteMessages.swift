import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The helper of the agent that asks. The screen shows its name.
public struct RemoteSubagent: Decodable, Sendable, Equatable {
    public let id, name: String
}

/// A request that waits for the person. The phone must show every text of it.
public struct RemoteApproval: Decodable, Sendable, Equatable {
    /// More text than this cannot be read on a phone. The computer has the same rule.
    static let maxCharacters = 20_000

    public let turnID, callID: String
    public let kind, tool, title, detail, reason, arguments: String
    public let folderID, folderName: String
    public let choices: [String]
    public let sessionWarning: String
    /// What an approval for the session covers: `action` or `kind`. Nothing when the request offers none. The
    /// hash does not cover it, because the choices say if the request offers the approval.
    public let sessionReach: String?
    public let subagent: RemoteSubagent?
    let complete: Bool

    enum CodingKeys: String, CodingKey {
        case turnID = "turn_id"
        case callID = "call_id"
        case kind, tool, title, detail, reason, arguments, choices, complete, subagent
        case folderID = "folder_id"
        case folderName = "folder_name"
        case sessionWarning = "session_warning"
        case sessionReach = "session_reach"
    }

    /// `false` when the phone can only say "Approve this on your computer".
    public var canBeShown: Bool {
        // Python counts code points. A Swift character can hold many of them.
        complete
            && [title, detail, reason, arguments].map(\.unicodeScalars.count).reduce(0, +) <= Self.maxCharacters
    }

    /// The hash of everything that the person reads before the answer.
    var hash: String {
        var bytes = CanonicalBytes("skynet-remote/message/approval")
        for text in [
            kind, tool, title, detail, reason, arguments, folderID, folderName, sessionWarning, subagent?.id ?? "",
            subagent?.name ?? "",
        ] {
            bytes.add(text)
        }
        bytes.add(choices.count)
        for choice in choices { bytes.add(choice) }
        return Data(SHA256.hash(data: bytes.data)).base64URL
    }
}

/// What the person allows on the computer. The phone uses it only for its screens.
public struct RemoteLimits: Decodable, Sendable, Equatable {
    public struct Folder: Decodable, Sendable, Equatable {
        public let id, name: String

        enum CodingKeys: String, CodingKey {
            case id = "folder_id"
            case name
        }
    }

    public struct Group: Decodable, Sendable, Equatable {
        public let group: String
        /// `allowed`, `off` or `not_built`.
        public let state: String
    }

    public let allChats: Bool
    public let folders: [Folder]
    public let highestMode: String
    public let groups: [Group]
    public let sessionApproval: Bool

    enum CodingKeys: String, CodingKey {
        case allChats = "all_chats"
        case folders, groups
        case highestMode = "highest_mode"
        case sessionApproval = "session_approval"
    }
}

/// What the computer knows about an earlier command of this phone.
public struct RemoteCommandStatus: Decodable, Sendable, Equatable {
    /// `refused` means that the computer did not start it. After `done`, `code` says if it worked: with `failed`
    /// or `result_unknown`, a part of the work can have happened. `notKnown` is final only 65 seconds after the
    /// phone made the command, because a route can still bring it. Before that, ask again.
    public enum State: String, Decodable, Sendable {
        case done, refused, running
        case notKnown = "not_known"
    }

    public let state: State
    /// `ok`, or why it was refused or failed. `result_unknown` after a stop of the app: the work can have happened.
    public let code, reason, message: String?
    /// What the command made, such as `turn_id` or `queued_message_id`.
    public let ids: [String: String]?
}

/// All messages that wait for the end of a turn.
public struct RemoteQueue: Decodable, Sendable, Equatable {
    public struct Message: Decodable, Sendable, Equatable {
        public let id, text: String
        public let mediaNames: [String]
        /// `nil` for a message from the computer.
        public let fromDevice: String?
        public let model: String?
        public let permissionMode: String
        public let planMode: Bool
        public let queuedAt: Int
        /// Why the message could not start.
        public let problem: String?

        enum CodingKeys: String, CodingKey {
            case text, model, problem
            case id = "queued_message_id"
            case mediaNames = "media_names"
            case fromDevice = "from_device"
            case permissionMode = "permission_mode"
            case planMode = "plan_mode"
            case queuedAt = "queued_at"
        }
    }

    /// `true` when nothing starts until the person says so.
    public let held: Bool
    public let messages: [Message]
}

/// The answer to one command.
public struct RemoteResult: Sendable {
    public let commandID: String
    public let type: String
    /// `nil` when the command worked.
    public let error: RemoteControlError?
    /// A short code of the computer, such as `branch_exists`, and its plain text.
    public let reason, message: String
    /// `true` for the first result of a command that was sent again. It can miss fields.
    public let isRepeated: Bool
    /// The fields of the command in `protocol.schema.json`, as JSON.
    public let body: Data
}

/// One event in a signed batch. A field is `nil` when the type does not have it.
///
/// An older app keeps an event with an unknown type and must not fail on it.
public struct RemoteEvent: Decodable, Sendable {
    /// Such as `chat.event`. All types are in `protocol.schema.json`.
    public let type: String
    public let chatID, eventID, turnID, callID, device, terminalID, shellID, reason: String?
    /// In `chat.event`, the JSON text of one event of the chat stream contract. In `terminal.output`, the output.
    public let data: String?
    public let isExpired: Bool?
    /// The place in the terminal after `data`, in code points, and how many before `data` are gone.
    public let position, skipped: Int?
    /// Give this to the terminal view before `data`: the modes that programs set in the part that is gone.
    public let modes: String?
    public let approval: RemoteApproval?
    public let limits: RemoteLimits?
    public let queue: RemoteQueue?
    /// In `new_chat.progress`: the start that it belongs to, `clone` or `start`, and how far it is.
    public let clientTurnID, step: String?
    public let percent: Int?

    enum CodingKeys: String, CodingKey {
        case type, device, reason, data, position, skipped, modes, approval, limits, queue, step, percent
        case clientTurnID = "client_turn_id"
        case shellID = "shell_id"
        case chatID = "chat_id"
        case eventID = "event_id"
        case turnID = "turn_id"
        case callID = "call_id"
        case terminalID = "terminal_id"
        case isExpired = "expired"
    }
}
