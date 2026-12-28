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
    }

    private(set) var rows: [Row]?
    private(set) var loadFailure: RelayFailure?
    private(set) var removeFailure: RelayFailure?
    /// The computer that is open now.
    private(set) var current: ComputerChatsModel?

    @ObservationIgnored let services: ComputerServices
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
            guard rows == nil, let saved = try? services.store.pairings(), !saved.isEmpty else { return }
            rows = saved.map { Row(id: $0.id, name: $0.name, platform: nil, status: .unknown) }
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

    func makeAddModel(replacing computerID: String? = nil) -> AddComputerModel {
        let model = AddComputerModel(services: services, replacing: computerID)
        // The old connection must not act on the new pairing.
        model.willSave = { [weak self] id in
            if let self, current?.computer.id == id { closeCurrent() }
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
    func enteredBackground() {
        services.unlock.lock()
        tell { await $0.enterBackground() }
    }

    func leftFront() { tell { await $0.leaveFront() } }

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
        try services.store.deleteAll()
    }

    private func closeCurrent() {
        current?.close()
        current = nil
    }
}
