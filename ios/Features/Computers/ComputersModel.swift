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

    @ObservationIgnored let services: ComputerServices

    init(services: ComputerServices) {
        self.services = services
    }

    /// Loads the list. After an error the loaded rows stay.
    func load() async {
        do {
            let computers = try await services.directory.computers()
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
        } catch is CancellationError {
            return
        } catch {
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

    func makeAddModel(replacing computerID: String? = nil) -> AddComputerModel {
        AddComputerModel(services: services, replacing: computerID)
    }

    /// Removes the pairing on the server, then on the phone. After an error the person can try again.
    func remove(_ computerID: String) async {
        removeFailure = nil
        do {
            do {
                try await services.directory.remove(computerID)
            } catch RelayFailure.removed {
                // The server has no such pairing any more.
            }
            if current?.computer.id == computerID { closeCurrent() }
            try services.store.delete(computerID)
            await load()
        } catch {
            removeFailure = error as? RelayFailure ?? .unreachable
        }
    }

    /// Deletes the device keys and all pairings. It needs no connection.
    func signOut() throws {
        closeCurrent()
        services.unlock.lock()
        rows = nil
        try services.store.deleteAll()
    }

    private func closeCurrent() {
        current?.close()
        current = nil
    }
}
