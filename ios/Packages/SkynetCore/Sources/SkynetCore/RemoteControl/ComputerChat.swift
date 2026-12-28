import Foundation

/// The permission mode of a chat, from the narrowest to the widest.
public enum ComputerChatMode: String, CaseIterable, Comparable, Sendable {
    case supervised
    case autoAcceptEdits = "auto_accept_edits"
    case auto
    case fullAccess = "full_access"

    /// Reads a mode name. An older computer can still send an old name.
    public init?(name: String) {
        switch name {
        case "ask": self = .supervised
        case "auto_safe": self = .auto
        case "yolo": self = .fullAccess
        default: self.init(rawValue: name)
        }
    }

    public static func < (left: Self, right: Self) -> Bool {
        allCases.firstIndex(of: left)! < allCases.firstIndex(of: right)!
    }
}

/// A group of commands that a computer can support and allow.
public enum ComputerCommandGroup: String, CaseIterable, Sendable {
    case chats, controls, changes, tasks, attachments, terminal, files, git, route
    case newChat = "new_chat"
}

/// The limits that the computer sends. They only shape the screens: the computer always checks again.
public struct ComputerPolicy: Equatable, Sendable {
    /// A folder that the person approved for the phone.
    public struct Folder: Identifiable, Equatable, Sendable {
        public let id: String
        public let name: String

        public init(id: String, name: String) {
            self.id = id
            self.name = name
        }
    }

    public var highestMode: ComputerChatMode
    public var supportedGroups: Set<ComputerCommandGroup>
    public var allowedGroups: Set<ComputerCommandGroup>
    public var folders: [Folder]
    /// "Allow for this session" is on.
    public var allowsSessionApproval: Bool

    public init(
        highestMode: ComputerChatMode, supportedGroups: Set<ComputerCommandGroup>,
        allowedGroups: Set<ComputerCommandGroup>, folders: [Folder] = [], allowsSessionApproval: Bool = false
    ) {
        self.highestMode = highestMode
        self.supportedGroups = supportedGroups
        self.allowedGroups = allowedGroups
        self.folders = folders
        self.allowsSessionApproval = allowsSessionApproval
    }
}

/// An approval that waits. The hash of an answer covers this value, so the value on the screen
/// is the value that the person approves.
public struct ComputerChatApproval: Identifiable, Equatable, Sendable {
    public enum Kind: String, CaseIterable, Sendable {
        case command, other
        case fileChange = "file_change"
        case fileRead = "file_read"
        case mcpTool = "mcp_tool"
    }

    /// What "Allow for this session" covers.
    public enum Reach: String, Sendable {
        /// Only the same action again.
        case action
        /// Every action of the same kind.
        case kind
    }

    /// The call id.
    public let id: String
    public let turnID: String
    public let kind: Kind
    public let tool: String
    /// The full arguments. Nothing when the computer did not send all of them.
    public let command: String?
    /// The id of an approved folder.
    public let folder: String
    public let folderName: String
    /// What the computer says about the request. Each one can be empty.
    public let title, detail, reason: String
    /// The choices that the request offers. The hash covers them.
    public let choices: [String]
    /// What an approval for the whole session would allow. It can be empty.
    public let sessionWarning: String
    /// Nothing when the request does not offer an approval for the session.
    public let sessionReach: Reach?
    /// The name of the subagent that asks, or its id when the computer knows no name.
    public let subagent: String?
    /// The request of the computer. An approval covers its hash.
    public let request: RemoteApproval?

    public init(
        id: String, turnID: String, kind: Kind, tool: String, command: String?, folder: String,
        folderName: String = "", title: String = "", detail: String = "", reason: String = "",
        choices: [String] = [], sessionWarning: String = "", sessionReach: Reach? = nil, subagent: String? = nil,
        request: RemoteApproval? = nil
    ) {
        self.id = id
        self.turnID = turnID
        self.kind = kind
        self.tool = tool
        self.command = command
        self.folder = folder
        self.folderName = folderName
        self.title = title
        self.detail = detail
        self.reason = reason
        self.choices = choices
        self.sessionWarning = sessionWarning
        self.sessionReach = sessionReach
        self.subagent = subagent
        self.request = request
    }
}

/// Questions that wait for one answer.
public struct ComputerChatQuestion: Identifiable, Equatable, Sendable {
    public struct Option: Equatable, Sendable {
        public let label: String
        public let details: String

        public init(label: String, details: String = "") {
            self.label = label
            self.details = details
        }
    }

    public struct Item: Identifiable, Equatable, Sendable {
        public let id: String
        public let text: String
        public let options: [Option]
        public let allowsSeveral: Bool
        public let isOptional: Bool
        /// Such as the server that asks. Empty for none.
        public let header: String
        /// The page that the person must visit before they accept. Empty for none.
        public let link: String
        public let isSkippable: Bool
        /// The person accepts or declines. No option and no text answers it.
        public let isConfirmation: Bool

        public init(
            id: String, text: String, options: [Option], allowsSeveral: Bool = false, isOptional: Bool = false,
            header: String = "", link: String = "", isSkippable: Bool = false, isConfirmation: Bool = false
        ) {
            self.id = id
            self.text = text
            self.options = options
            self.allowsSeveral = allowsSeveral
            self.isOptional = isOptional
            self.header = header
            self.link = link
            self.isSkippable = isSkippable
            self.isConfirmation = isConfirmation
        }
    }

    /// The call id.
    public let id: String
    public let turnID: String
    public let items: [Item]
    /// The name of the subagent that asks.
    public let subagent: String?

    public init(id: String, turnID: String, items: [Item], subagent: String? = nil) {
        self.id = id
        self.turnID = turnID
        self.items = items
        self.subagent = subagent
    }

    /// The person can end the question without an answer. For a confirmation, this declines it.
    public var isSkippable: Bool { items.contains(where: \.isSkippable) }
    public var isConfirmation: Bool { items.contains(where: \.isConfirmation) }
    /// False when only the computer can take the answer: an item has nothing to read, or a
    /// confirmation has options or other questions next to it.
    public var canBeAnswered: Bool {
        !items.isEmpty && Set(items.map(\.id)).count == items.count
            && !items.contains { $0.text.isEmpty && $0.header.isEmpty }
            && (!isConfirmation || items.count == 1 && items[0].options.isEmpty)
    }
    /// The answer that accepts a confirmation.
    public var acceptance: [String: [String]] { items.first.map { [$0.id: ["accept"]] } ?? [:] }
}

public struct ComputerChatQueuedMessage: Identifiable, Equatable, Sendable {
    public let id: String
    public let text: String
    /// The names of the files of the message.
    public let mediaNames: [String]

    public init(id: String, text: String, mediaNames: [String] = []) {
        self.id = id
        self.text = text
        self.mediaNames = mediaNames
    }
}

/// Everything around the transcript: what runs, what waits, and in which mode.
public struct ComputerChatStatus: Equatable, Sendable {
    /// What the next turn runs with, apart from its mode. Another device can change it at any time.
    public struct Settings: Equatable, Sendable {
        public var model: String?
        public var effort: String?
        public var isFast: Bool
        public var isPlanning: Bool

        public init(model: String? = nil, effort: String? = nil, isFast: Bool = false, isPlanning: Bool = false) {
            self.model = model
            self.effort = effort
            self.isFast = isFast
            self.isPlanning = isPlanning
        }
    }

    public var mode: ComputerChatMode
    public var settings: Settings
    /// The id of the approved folder of the chat. Nothing when the computer does not send it.
    public var folderID: String?
    /// The way from the approved folder to the folder of the chat; empty when they are the same folder. Nothing
    /// when the computer does not send it.
    public var folderPath: String?
    public var title: String?
    /// Nothing when no turn runs.
    public var turnID: String?
    public var turnStartedAt: Date?
    public var approvals: [ComputerChatApproval]
    public var questions: [ComputerChatQuestion]
    public var queue: [ComputerChatQueuedMessage]
    /// True when nothing of the queue starts until the person says so, for example after a stop.
    public var isQueueHeld: Bool
    /// The name of the device that answered a request, by call id.
    public var answeredBy: [String: String]
    /// True when the chat has messages before the first one here.
    public var hasOlder: Bool
    /// True when a message or the turn is too large, and a part of it is only on the computer.
    public var isCut: Bool
    /// Goes up when a tool starts or ends, or when a task in the background ends. The tasks and the
    /// changed files of the chat can then be different.
    public var workChanges: Int

    public init(
        mode: ComputerChatMode, settings: Settings = Settings(), folderID: String? = nil, folderPath: String? = nil,
        title: String? = nil, turnID: String? = nil, turnStartedAt: Date? = nil,
        approvals: [ComputerChatApproval] = [], questions: [ComputerChatQuestion] = [],
        queue: [ComputerChatQueuedMessage] = [], isQueueHeld: Bool = false, answeredBy: [String: String] = [:],
        hasOlder: Bool = false, isCut: Bool = false, workChanges: Int = 0
    ) {
        self.mode = mode
        self.settings = settings
        self.folderID = folderID
        self.folderPath = folderPath
        self.title = title
        self.turnID = turnID
        self.turnStartedAt = turnStartedAt
        self.approvals = approvals
        self.questions = questions
        self.queue = queue
        self.isQueueHeld = isQueueHeld
        self.answeredBy = answeredBy
        self.hasOlder = hasOlder
        self.isCut = isCut
        self.workChanges = workChanges
    }

    /// The call ids of all requests that wait.
    public var waitingIDs: [String] { approvals.map(\.id) + questions.map(\.id) }
}

/// A text of the person with the ids of files that are on the computer.
public struct ComputerChatText: Equatable, Sendable {
    public let text: String
    public let mediaIDs: [String]

    public init(_ text: String, mediaIDs: [String] = []) {
        self.text = text
        self.mediaIDs = mediaIDs
    }
}

public enum ComputerChatAction: Equatable, Sendable {
    /// Starts a turn.
    case send(ComputerChatText)
    /// Goes into the turn that runs.
    case steer(ComputerChatText, turnID: String)
    /// Waits for the end of the turn that runs.
    case queue(ComputerChatText)
    case takeBack(messageID: String)
    /// Starts a held queue again.
    case resumeQueue
    case stop(turnID: String)
    case compact
    /// Approves one time. It has the full request, because the signature covers its hash.
    case approve(ComputerChatApproval)
    case deny(ComputerChatApproval)
    /// Gives the picked labels or the typed text for each question id.
    case answer(ComputerChatQuestion, [String: [String]])
    case skip(ComputerChatQuestion)
}
