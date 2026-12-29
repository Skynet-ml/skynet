import SkynetCore

/// Everything that a start sends. The computer checks each id again.
struct ComputerNewChatRequest: Equatable, Sendable {
    /// Where the chat works. A repository always has a branch here.
    enum Target: Equatable, Sendable {
        case folder(String)
        case repository(String, branch: String)
    }

    /// The computer starts at most one chat for it.
    let clientTurnID: String
    let text: String
    let target: Target
    let model: String
    let accountID: String?
    let effort: String?
    let isFast: Bool
    let isPlanning: Bool
    let mode: ComputerChatMode
    let language: String
    let timeZone: String
}

/// What became of a start with a lost answer.
enum ComputerNewChatResult: Equatable, Sendable {
    case started(chatID: String)
    /// The computer did not get it. No chat started.
    case notStarted
    /// The computer refused it, or could not start it, for this reason. No chat started.
    case refused(code: String)
    /// The computer still works on it, or does not know the result.
    case unknown
}

enum ComputerNewChatEvent: Equatable, Sendable {
    case state(RelayState)
    /// The limits, a sign-in or another choice changed. The model reads the report again.
    case reportChanged
}

/// The `new_chat` commands of one computer. Errors are `RelayFailure`; each other error of
/// `start` counts as a lost answer.
@MainActor
protocol ComputerNewChatLink {
    /// Gives the present state first. The computer is in use while someone reads the stream. The
    /// stream ends when the computer is closed.
    func events() async -> AsyncStream<ComputerNewChatEvent>
    /// Connects again at once.
    func retry() async
    /// Opens no sign-in on the computer.
    func report() async throws -> ComputerNewChatReport
    /// Sends one time and returns the id of the chat.
    func start(_ request: ComputerNewChatRequest) async throws -> String
    /// Reads what became of a start. It never starts a chat.
    func result(of clientTurnID: String) async throws -> ComputerNewChatResult
}

/// The last choices for each folder, on this phone only.
@MainActor
protocol ComputerNewChatMemory {
    func settings(computerID: String, key: String) -> ComputerNewChatSettings?
    func save(_ settings: ComputerNewChatSettings, computerID: String, key: String)
    func delete(computerID: String)
    func deleteAll()
}

/// A pairing store that also deletes the last choices when a pairing ends or gets a new one in its
/// place. Every end of a pairing goes through the store.
struct ComputerPairingStoreWithMemory: ComputerPairingStore {
    let store: any ComputerPairingStore
    let memory: any ComputerNewChatMemory

    func pairings() throws -> [SavedComputer] { try store.pairings() }

    func save(_ computer: SavedComputer) throws {
        memory.delete(computerID: computer.id)
        try store.save(computer)
    }

    func delete(_ computerID: String) throws {
        memory.delete(computerID: computerID)
        try store.delete(computerID)
    }

    func deleteAll() throws {
        memory.deleteAll()
        try store.deleteAll()
    }
}
