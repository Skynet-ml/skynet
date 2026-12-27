import Foundation
import Observation
import SkynetCore

/// The chats of one computer.
@MainActor
@Observable
final class ComputerChatsModel {
    enum Access: Equatable {
        case locked
        case noPasscode
        case open
    }

    let computer: PairedComputer
    private(set) var access = Access.locked
    private(set) var connection = RelayState.connecting
    /// Nothing before the first list arrives. The list stays when the computer goes offline.
    private(set) var chats: [ComputerChat]?
    private(set) var listFailure: RelayFailure?

    @ObservationIgnored private let services: ComputerServices
    @ObservationIgnored private var link: (any ComputerConnection)?
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    @ObservationIgnored private var isAsking = false

    init(computer: PairedComputer, services: ComputerServices) {
        self.computer = computer
        self.services = services
    }

    /// The text to show about the connection.
    var failure: RelayFailure? {
        switch connection {
        case .waiting(let failure), .stopped(let failure): failure
        case .connecting, .connected: listFailure
        }
    }

    var isStopped: Bool {
        if case .stopped = connection { true } else { false }
    }

    /// The person must pair again before this computer works.
    var needsPairing: Bool {
        connection == .stopped(.keyChanged) || connection == .stopped(.removed)
    }

    /// Asks for Face ID or the passcode, then connects. A second call does nothing, so a view
    /// that appears again does not ask.
    func open() async {
        guard access != .open, !isAsking else { return }
        isAsking = true
        defer { isAsking = false }
        do {
            try await services.unlock.unlock(computer.id)
        } catch {
            access = error as? UnlockFailure == .noPasscode ? .noPasscode : .locked
            return
        }
        access = .open
        if link == nil { connect() }
    }

    /// Opening a computer from the list asks again when the last answer is too old.
    func lockIfExpired() {
        if !services.unlock.isOpen(computer.id) { access = .locked }
    }

    /// Tries again at once.
    func retry() async {
        if listFailure != nil {
            close()
            connect()
        } else {
            await link?.start()
        }
    }

    func close() {
        for task in tasks { task.cancel() }
        tasks = []
        if let link { Task { await link.stop() } }
        link = nil
    }

    private func connect() {
        let link = services.connect(computer)
        self.link = link
        connection = .connecting
        listFailure = nil
        tasks = [
            Task { [weak self] in
                for await state in await link.states() {
                    guard !Task.isCancelled else { return }
                    self?.update(state)
                }
            },
            Task { [weak self] in
                do {
                    for try await chats in await link.chats() {
                        guard !Task.isCancelled else { return }
                        self?.chats = chats
                    }
                } catch {
                    guard !Task.isCancelled else { return }
                    self?.listFailure = error as? RelayFailure ?? .unreachable
                }
            },
            Task { await link.start() },
        ]
    }

    private func update(_ state: RelayState) {
        connection = state
        if state == .stopped(.removed) {
            // The keys have no use now, and this phone must not show the content any more.
            chats = nil
            try? services.store.delete(computer.id)
        }
    }
}
