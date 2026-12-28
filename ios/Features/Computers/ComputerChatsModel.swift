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

    let computer: SavedComputer
    private(set) var access = Access.locked
    private(set) var connection = RelayState.connecting
    /// Nothing before the first list arrives. The list stays when the computer goes offline.
    private(set) var chats: [ComputerChat]?
    private(set) var listFailure: RelayFailure?

    @ObservationIgnored private let services: ComputerServices
    @ObservationIgnored private var link: (any ComputerConnection)?
    @ObservationIgnored private var tasks: [Task<Void, Never>] = []
    @ObservationIgnored private var isAsking = false
    @ObservationIgnored private var isClosed = false
    /// The last chat that opened. Its screen owns it.
    @ObservationIgnored private weak var shown: ComputerChatModel<ChatTranscript>?

    init(computer: SavedComputer, services: ComputerServices) {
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
        guard access != .open, !isAsking, !isClosed else { return }
        isAsking = true
        defer { isAsking = false }
        do {
            try await services.unlock.unlock(computer.id)
        } catch {
            guard !isClosed else { return }
            access = error as? UnlockFailure == .noPasscode ? .noPasscode : .locked
            return
        }
        guard !isClosed else { return }
        access = .open
        if link == nil { connect() }
    }

    /// Nothing when the computer is locked or closed.
    func makeChat(_ chat: ComputerChat, hasConsent: Bool) -> ComputerChatModel<ChatTranscript>? {
        guard access == .open, let link = link?.chat(chat.id) else { return nil }
        let kept = services.drafts.take(chat.id, of: computer.id)
        kept?.move(to: link)
        let model = kept ?? ComputerChatModel(
            computer: computer, chatID: chat.id, title: chat.title, link: link, unlock: services.unlock,
            hasConsent: hasConsent)
        model.hasConsent = hasConsent
        shown = model
        return model
    }

    /// Keeps the draft, the files and the typed answers of the chat on the screen for the next time
    /// that the person opens it. Call it before a push takes the chat from the screen.
    func keepUnsent() {
        guard let shown, shown.hasUnsent, !shown.isClosed, !needsPairing else { return }
        shown.pause()
        services.drafts.keep(shown)
    }

    /// Opening a computer from the list asks again when the last answer is too old.
    func lockIfExpired() {
        if !services.unlock.isOpen(computer.id) { access = .locked }
    }

    /// Tries again at once.
    func retry() async {
        if listFailure != nil {
            disconnect()
            connect()
        } else {
            await link?.start()
        }
    }

    /// Looks at the connection at once, because iOS can stop it in the background.
    func returnToFront() async { await link?.returnToFront() }

    /// Ends the use of this model, for example after a removal or a sign-out.
    func close() {
        isClosed = true
        access = .locked
        chats = nil
        listFailure = nil
        disconnect()
    }

    private func disconnect() {
        services.drafts.disconnect(computer.id)
        for task in tasks { task.cancel() }
        if let link {
            // The start can still run, and a start after the stop would connect again.
            Task { [tasks] in
                await tasks.last?.value
                await link.stop()
            }
        }
        tasks = []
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
                        self?.update(chats)
                    }
                } catch {
                    guard !Task.isCancelled else { return }
                    self?.listFailure = error as? RelayFailure ?? .unreachable
                }
            },
            Task {
                guard !Task.isCancelled else { return }
                await link.start()
            },
        ]
    }

    /// The list and the state come from two streams, so a list can arrive after the removal.
    private func update(_ chats: [ComputerChat]) {
        if connection != .stopped(.removed) { self.chats = chats }
    }

    private func update(_ state: RelayState) {
        connection = state
        if state == .stopped(.removed) {
            // The keys have no use now, and this phone must not show the content any more.
            chats = nil
            services.drafts.forget(computer.id)
            try? services.store.delete(computer.id)
        }
    }
}

/// The chats that a push took from the screen before the person sent the draft. They are only in memory.
@MainActor
final class ComputerDrafts {
    private struct Key: Hashable {
        let computerID: String
        let chatID: String
    }

    private var chats: [Key: ComputerChatModel<ChatTranscript>] = [:]

    func keep(_ chat: ComputerChatModel<ChatTranscript>) {
        chats[Key(computerID: chat.computer.id, chatID: chat.chatID)] = chat
    }

    /// The chat goes back to the screen.
    func take(_ chatID: String, of computerID: String) -> ComputerChatModel<ChatTranscript>? {
        chats.removeValue(forKey: Key(computerID: computerID, chatID: chatID))
    }

    /// The connection of the computer ends. Its chats wait for the next one.
    func disconnect(_ computerID: String) {
        for (key, chat) in chats where key.computerID == computerID { chat.disconnect() }
    }

    /// The pairing ended or changed.
    func forget(_ computerID: String) {
        for (key, chat) in chats where key.computerID == computerID {
            chat.close()
            chats[key] = nil
        }
    }

    /// The account ended.
    func forgetAll() {
        for chat in chats.values { chat.close() }
        chats = [:]
    }
}
