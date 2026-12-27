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
    public let subagent: RemoteSubagent?
    let complete: Bool

    enum CodingKeys: String, CodingKey {
        case turnID = "turn_id"
        case callID = "call_id"
        case kind, tool, title, detail, reason, arguments, choices, complete, subagent
        case folderID = "folder_id"
        case folderName = "folder_name"
        case sessionWarning = "session_warning"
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
    public let chatID, eventID, turnID, callID, device, terminalID, reason: String?
    /// In `chat.event`, the JSON text of one event of the chat stream contract. In `terminal.output`, the output.
    public let data: String?
    public let isExpired: Bool?
    /// The place in the terminal after `data`, in code points, and how many before `data` are gone.
    public let position, skipped: Int?
    /// Give this to the terminal view before `data`: the modes that programs set in the part that is gone.
    public let modes: String?
    public let approval: RemoteApproval?
    public let limits: RemoteLimits?

    enum CodingKeys: String, CodingKey {
        case type, device, reason, data, position, skipped, modes, approval, limits
        case chatID = "chat_id"
        case eventID = "event_id"
        case turnID = "turn_id"
        case callID = "call_id"
        case terminalID = "terminal_id"
        case isExpired = "expired"
    }
}
