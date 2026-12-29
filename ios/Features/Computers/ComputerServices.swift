import Foundation
import SkynetCore

/// The computers of the account on the server. Errors are `RelayFailure`.
protocol ComputerDirectory: Sendable {
    func computers() async throws -> [Computer]
    /// Removes the pairing of this phone with the computer.
    func remove(_ computerID: String) async throws
}

/// The pairings and the device keys of this phone.
@MainActor
protocol ComputerPairingStore {
    func pairings() throws -> [SavedComputer]
    func save(_ computer: SavedComputer) throws
    /// Deletes the pairing and the keys that this phone made for it.
    func delete(_ computerID: String) throws
    func deleteAll() throws
}

/// One pairing. Errors are `PairingFailure` or `RelayFailure`.
protocol ComputerPairing: AnyObject, Sendable {
    /// Reads the code, makes the device keys and sends the request.
    func start(code: String) async throws -> PairingOffer
    /// Tells if both screens show the same digits. Only an offer with `needsConfirmation` needs it.
    func confirm(_ isSame: Bool)
    /// Returns after "Allow" on the computer. It ends with an error when its task is cancelled.
    func waitForAllow() async throws -> SavedComputer
    /// Ends the request and deletes the new device keys, also when `start` still runs.
    func cancel()
}

@MainActor
protocol CameraPermission {
    /// Asks the person only when they did not answer before.
    func request() async -> Bool
}

enum UnlockFailure: Error, Equatable {
    case cancelled
    /// The phone has no Face ID, no Touch ID and no passcode.
    case noPasscode
}

/// Opens the command key of a computer with Face ID or the passcode. It throws `UnlockFailure`.
@MainActor
protocol ComputerKeyUnlocking {
    /// A new question replaces the one before it.
    func unlock(_ computerID: String) async throws
    func lock()
}

/// The open connection to one computer. The adapter has a `RoutedRelay` and reads its messages.
@MainActor
protocol ComputerConnection {
    /// Nothing when there is no way to the computer.
    var routes: (any ComputerRouting)? { get }
    func states() async -> AsyncStream<RelayState>
    /// Gives the complete list at the start and after each change.
    func chats() async -> AsyncThrowingStream<[ComputerChat], any Error>
    /// One chat over this connection. Nothing when the connection cannot read a chat.
    func chat(_ id: String) -> (any ComputerChatLink<ChatTranscript>)?
    /// The start of a new chat over this connection. Nothing when the saved keys cannot be read.
    func newChat(_ starts: ComputerNewChatStarts) -> (any ComputerNewChatLink)?
    /// Sends the commands that belong to no chat. Nothing when the connection cannot send.
    var relay: (any ComputerRelay)? { get }
    /// What the computer allows this phone. The last limits come first.
    func policies() async -> AsyncStream<ComputerPolicy>
    /// Connects, or tries again at once.
    func start() async
    /// The app is in front again, so the open stream can be dead.
    func returnToFront() async
    /// The app is on the screen but not active, for example during a question of iOS.
    func leaveFront() async
    func enterBackground() async
    func stop() async
}

/// Everything that the computer screens need from the app.
@MainActor
struct ComputerServices {
    let directory: any ComputerDirectory
    let store: any ComputerPairingStore
    let camera: any CameraPermission
    let unlock: ComputerUnlock
    let routeSettings: any ComputerRouteSettings
    let makePairing: () -> any ComputerPairing
    let connect: (SavedComputer) -> any ComputerConnection
    let newChatMemory: any ComputerNewChatMemory
    /// The computers of one account share it, and it stays when the open computer changes.
    let drafts = ComputerDrafts()

    /// `store` deletes from it. The default keeps nothing on the disk.
    let unanswered: UnansweredCommands

    init(
        directory: any ComputerDirectory, store: any ComputerPairingStore, camera: any CameraPermission,
        unlock: ComputerUnlock, routeSettings: any ComputerRouteSettings,
        makePairing: @escaping () -> any ComputerPairing,
        connect: @escaping (SavedComputer) -> any ComputerConnection,
        newChatMemory: any ComputerNewChatMemory = ComputerNewChatDefaults(),
        unanswered: UnansweredCommands = UnansweredCommands()
    ) {
        self.directory = directory
        self.store = ComputerPairingStoreWithMemory(store: store, memory: newChatMemory)
        self.camera = camera
        self.unlock = unlock
        self.routeSettings = routeSettings
        self.makePairing = makePairing
        self.connect = connect
        self.newChatMemory = newChatMemory
        self.unanswered = unanswered
    }
}
