import Foundation
import Observation
import SkynetCore

/// The list of computers in the Chat tab and in Account.
@MainActor
@Observable
final class ComputersModel {
    enum Status: Equatable {
        case notPaired
        case online
        case offline(lastSeen: Date?)
    }

    struct Row: Identifiable, Equatable {
        let id: String
        let name: String
        /// Nothing but the name is known of a computer that is not paired.
        let platform: Computer.Platform?
        let status: Status
    }

    private(set) var rows: [Row]?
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
    @ObservationIgnored private weak var adding: AddComputerModel?

    init(services: ComputerServices) {
        self.services = services
    }

    /// Loads the list. After an error the loaded rows stay.
    func load() async {
        startedLoad += 1
        let load = startedLoad
        do {
            let computers = try await services.directory.computers()
            guard load > shownLoad else { return }
            let paired = Set(try services.store.pairings().map(\.id))
            rows = computers.filter(\.isPhoneControlOn).map { computer in
                let isPaired = paired.contains(computer.id)
                let known: Status = computer.isOnline ? .online : .offline(lastSeen: computer.lastSeen)
                return Row(
                    id: computer.id, name: computer.name,
                    platform: isPaired ? computer.platform : nil,
                    status: isPaired ? known : .notPaired)
            }
            loadFailure = nil
            shownLoad = load
        } catch is CancellationError {
            return
        } catch {
            guard load > shownLoad else { return }
            shownLoad = load
            loadFailure = error as? RelayFailure ?? .unreachable
        }
    }

    /// Selects a paired computer. A computer that is open keeps its connection.
    @discardableResult
    func select(_ computerID: String) -> ComputerChatsModel? {
        if let current, current.computer.id == computerID, !current.isStopped {
            current.lockIfExpired()
            return current
        }
        closeCurrent()
        guard let computer = try? services.store.pairings().first(where: { $0.id == computerID }) else {
            return nil
        }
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
            try services.store.delete(computerID)
            await load()
        } catch {
            guard account == signOuts else { return }
            removeFailure = error as? RelayFailure ?? .unreachable
        }
    }

    /// The command keys end with the move to the background, so the next use asks again.
    func enteredBackground() { services.unlock.lock() }

    func returnedToFront() async { await current?.returnToFront() }

    /// The link of the account ended, but the same person can come back. The pairings stay.
    func disconnect() {
        closeCurrent()
        services.unlock.lock()
    }

    /// Deletes the device keys and all pairings. It needs no connection.
    func signOut() throws {
        signOuts += 1
        shownLoad = startedLoad
        adding?.cancel()
        closeCurrent()
        services.unlock.lock()
        rows = nil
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
