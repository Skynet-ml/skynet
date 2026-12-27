/// The permission mode of a computer chat, from the narrowest to the widest.
enum ComputerControlMode: String, CaseIterable, Comparable, Sendable {
    case supervised
    case autoAcceptEdits = "auto_accept_edits"
    case auto
    case fullAccess = "full_access"

    static func < (left: Self, right: Self) -> Bool {
        allCases.firstIndex(of: left)! < allCases.firstIndex(of: right)!
    }
}

/// What the next turn of the chat runs with.
struct ComputerControlSettings: Equatable, Sendable {
    /// The value of the model. Nothing when nobody chose one.
    var model: String?
    /// Nothing for the default of the model.
    var effort: String?
    var isFast: Bool
    var mode: ComputerControlMode
    var isPlanning: Bool
}

/// A model that this chat can use, from the capability report of the computer.
struct ComputerControlModel: Identifiable, Equatable, Sendable {
    /// The value that a command sends.
    let id: String
    let name: String
    let efforts: [String]
    let hasFastAnswers: Bool
    let modes: [ComputerControlMode]
    let hasPlanMode: Bool
}

/// A plan of the agent that waits for an answer.
struct ComputerProposedPlan: Identifiable, Equatable, Sendable {
    /// It names the message and its text, so the computer refuses an answer for an older plan.
    let id: String
    let markdown: String
}

struct ComputerControlsState: Equatable, Sendable {
    var settings: ComputerControlSettings
    var models: [ComputerControlModel]
    /// The mode of the turn that runs now. A change does not reach it.
    var runningMode: ComputerControlMode?
    var plan: ComputerProposedPlan?
}

/// One change for the next turn.
enum ComputerControlChange: Equatable, Sendable {
    case model(String)
    case effort(String?)
    case fastAnswers(Bool)
    case mode(ComputerControlMode)
    case planMode(Bool)
}

/// An approval that offers "Allow for this session".
struct ComputerSessionRequest: Identifiable, Equatable, Sendable {
    enum Kind: String, CaseIterable, Sendable {
        case command, other
        case fileChange = "file_change"
        case fileRead = "file_read"
        case mcpTool = "mcp_tool"
    }

    /// What one "Allow for this session" allows. The CLI decides it.
    enum Reach: String, Sendable {
        /// Only the same action again.
        case action
        /// Each action of this kind.
        case kind
    }

    /// The call id.
    let id: String
    let turnID: String
    let kind: Kind
    /// The complete text on the approval card, with visible marks.
    let shownAction: String
    let reach: Reach
}

/// The present limits of the computer, and what the phone can do now.
struct ComputerControlsAccess: Equatable, Sendable {
    var isConnected = true
    /// The person allows the use of AI.
    var hasConsent = true
    /// `fullAccess` only when its own switch is on.
    var highestMode: ComputerControlMode
    /// "Allow for this session" is on.
    var allowsSessionApproval = false
}

enum ComputerControlsError: Error, Equatable {
    /// The command did not leave the phone.
    case notSent
    /// The command left the phone and no answer came. The computer may have done it.
    case answerLost
    /// The computer refused the command with this code.
    case refused(String)
}

/// The `controls` commands of one chat. Each error is a `ComputerControlsError`.
///
/// It sends each command one time and never repeats it.
@MainActor
protocol ComputerControlling {
    /// Nothing before the limits are here, when the computer does not allow this group, and after
    /// the chat closed. The controls read it again after each wait.
    var access: ComputerControlsAccess? { get }
    /// True while exactly this request waits for an answer.
    func isWaiting(_ request: ComputerSessionRequest) -> Bool

    func state() async throws -> ComputerControlsState
    /// Returns all settings after the change.
    func change(_ change: ComputerControlChange) async throws -> ComputerControlSettings
    func approve(_ plan: ComputerProposedPlan, mode: ComputerControlMode) async throws -> ComputerControlSettings
    func revise(_ plan: ComputerProposedPlan, feedback: String) async throws -> ComputerControlSettings
    func allowForSession(_ request: ComputerSessionRequest) async throws
}

enum ComputerControlsConfirmation: Equatable, Sendable {
    /// The command key must be open. This asks only when the last answer is too old.
    case openKey
    /// Face ID or the passcode, each time.
    case askAgain
}

enum ComputerControlsConfirmError: Error {
    case cancelled
    /// The phone has no Face ID, no Touch ID and no passcode.
    case noPasscode
}

@MainActor
protocol ComputerControlsConfirming {
    func confirm(_ confirmation: ComputerControlsConfirmation) async throws
}
