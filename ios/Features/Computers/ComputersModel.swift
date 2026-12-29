import Foundation
import Observation
import SkynetCore

/// The list of computers in the Chat tab and in Account.
@MainActor
@Observable
final class ComputersModel {
    enum Status: Equatable {
        case notPaired
        /// The server does not answer, but a direct route can work.
        case unknown
        case online
        case offline(lastSeen: Date?)
    }

    struct Row: Identifiable, Equatable {
        let id: String
        let name: String
        /// Nothing but the name is known of a computer that is not paired.
        let platform: Computer.Platform?
        let status: Status
        var isPhoneControlOn = true
    }

    private var allRows: [Row]?
    /// The computers that the phone can use.
    var rows: [Row]? { allRows?.filter(\.isPhoneControlOn) }
    /// Also with phone control off, so that the person can always remove a pairing.
    var pairedRows: [Row] { (allRows ?? []).filter { $0.status != .notPaired } }
    private(set) var loadFailure: RelayFailure?
    private(set) var removeFailure: RelayFailure?
    /// The computer that is open now.
    private(set) var current: ComputerChatsModel?

    /// The starts of new chats with no known result, by computer, the newest last. They are only in memory.
    var unfinishedStarts: [String: [ComputerNewChatModel.Start]] = [:]

    @ObservationIgnored let services: ComputerServices
    @ObservationIgnored private let newChatStarts = ComputerNewChatStarts()
    /// Loads can overlap. The number of the newest load that started, and of the one on the screen.
    @ObservationIgnored private var startedLoad = 0
    @ObservationIgnored private var shownLoad = 0
    @ObservationIgnored private var signOuts = 0
    /// The last change of the app that the connection got. The next one waits for it.
    @ObservationIgnored private var appChange: Task<Void, Never>?
    @ObservationIgnored private weak var adding: AddComputerModel?

    init(services: ComputerServices) {
        self.services = services
    }

    /// Loads the list. After an error the loaded rows stay. With no rows, the list shows the
    /// computers that this phone knows, because a direct route needs no server.
    func load() async {
        startedLoad += 1
        let load = startedLoad
        do {
            let computers = try await services.directory.computers()
            guard load > shownLoad else { return }
            let paired = Set(try services.store.pairings().map(\.id))
            allRows = computers.map { computer in
                let isPaired = paired.contains(computer.id)
                let isOnline = computer.isOnline && computer.isPhoneControlOn
                let known: Status = isOnline ? .online : .offline(lastSeen: computer.lastSeen)
                return Row(
                    id: computer.id, name: computer.name,
                    platform: isPaired ? computer.platform : nil,
                    status: isPaired ? known : .notPaired, isPhoneControlOn: computer.isPhoneControlOn)
            }
            loadFailure = nil
            shownLoad = load
        } catch {
            // A cancelled request can end with an error of the connection.
            guard !Task.isCancelled, !(error is CancellationError), load > shownLoad else { return }
            shownLoad = load
            loadFailure = error as? RelayFailure ?? .unreachable
            guard allRows == nil, let saved = try? services.store.pairings(), !saved.isEmpty else { return }
            allRows = saved.map { Row(id: $0.id, name: $0.name, platform: nil, status: .unknown) }
        }
    }

    /// Selects a paired computer. A computer that is open keeps its connection. An unknown computer
    /// changes nothing, and another one keeps the unsent draft of the chat on the screen.
    @discardableResult
    func select(_ computerID: String) -> ComputerChatsModel? {
        if let current, current.computer.id == computerID, !current.isStopped {
            current.lockIfExpired()
            return current
        }
        guard let computer = try? services.store.pairings().first(where: { $0.id == computerID }) else {
            // The computer took this pairing out, so its screen has no use.
            if current?.computer.id == computerID { closeCurrent() }
            return nil
        }
        current?.keepUnsent()
        closeCurrent()
        current = ComputerChatsModel(computer: computer, services: services)
        return current
    }

    /// Without a pairing, a new chat has no place but the cloud.
    var hasPairing: Bool { (try? services.store.pairings().isEmpty) == false }

    /// The sheet uses the connection of the computer, because a second one would end the first.
    func newChat(on computer: SavedComputer) -> (any ComputerNewChatLink)? {
        select(computer.id)?.newChat(newChatStarts)
    }

    func makeAddModel(replacing computerID: String? = nil) -> AddComputerModel {
        let model = AddComputerModel(services: services, replacing: computerID)
        // The old connection must not act on the new pairing.
        model.willSave = { [weak self] id in
            guard let self else { return }
            if current?.computer.id == id { closeCurrent() }
            // The computer does not tell a new pairing about the commands of the old one.
            for start in unfinishedStarts[id] ?? [] { newChatStarts.forget(start.request.clientTurnID) }
            services.drafts.forget(id)
        }
        adding = model
        return model
    }

    /// Removes the pairing on the server, then on the phone. After an error the person can try again.
    func remove(_ computerID: String) async {
        removeFailure = nil
        let account = signOuts
        do {
            do {
                try await services.directory.remove(computerID)
            } catch RelayFailure.removed {
                // The server has no such pairing any more.
            }
            guard account == signOuts else { return }
            if current?.computer.id == computerID {
                closeCurrent()
                services.unlock.lock()
            }
            services.drafts.forget(computerID)
            try services.store.delete(computerID)
            await load()
        } catch {
            guard account == signOuts else { return }
            removeFailure = error as? RelayFailure ?? .unreachable
        }
    }

    /// The command keys end with the move to the background, so the next use asks again.
    func enteredBackground() {
        services.unlock.lock()
        tell { await $0.enterBackground() }
    }

    func leftFront() { tell { await $0.leaveFront() } }

    /// The connection knows if the app was in the background, so it decides about a new stream.
    func returnedToFront() async {
        tell { await $0.returnToFront() }
        await appChange?.value
    }

    private func tell(_ change: @escaping @MainActor (ComputerChatsModel) async -> Void) {
        appChange = Task { [current, previous = appChange] in
            await previous?.value
            if let current { await change(current) }
        }
    }

    /// The link of the account ended, but the same person can come back. The pairings stay.
    func disconnect() {
        closeCurrent()
        services.drafts.forgetAll()
        services.unlock.lock()
    }

    /// Deletes the device keys and all pairings. It needs no connection.
    func signOut() throws {
        signOuts += 1
        shownLoad = startedLoad
        adding?.cancel()
        closeCurrent()
        services.drafts.forgetAll()
        services.unlock.lock()
        allRows = nil
        loadFailure = nil
        removeFailure = nil
        unfinishedStarts = [:]
        try services.store.deleteAll()
    }

    private func closeCurrent() {
        current?.close()
        current = nil
    }
}
