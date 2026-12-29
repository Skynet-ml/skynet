import Foundation
import SkynetCore
import Synchronization
import UIKit

/// The computers of the account, from the server.
struct ServerComputerDirectory: ComputerDirectory {
    /// A connected computer tells the server that it is there more often than this.
    static let onlineTime: TimeInterval = 120

    let server: RemoteControlServer
    var now: @Sendable () -> Date = { .now }

    func computers() async throws -> [Computer] {
        let now = now()
        return try await server.computers().map { row in
            Computer(
                id: row.id ?? row.removalID, name: row.name,
                platform: row.platform.map { $0 == "mac" ? .mac : .windows },
                // The server does not say it for a computer that is not paired with this phone.
                isPhoneControlOn: row.isPhoneControlOn ?? true,
                isOnline: row.lastSeen.map { now.timeIntervalSince($0) < Self.onlineTime } ?? false,
                lastSeen: row.lastSeen)
        }
    }

    func remove(_ computerID: String) async throws {
        guard let id = try await server.computers().first(where: { $0.id == computerID })?.pairingID else {
            throw RelayFailure.removed
        }
        try await server.removePairing(id)
    }
}

/// One pairing through the server. The new keys exist only in its result until the store saves them.
final class ServerComputerPairing: ComputerPairing {
    private struct Work {
        var task: Task<SavedComputer, any Error>?
        var isCancelled = false
        /// The computer that got the request. It can allow this phone until its code ends.
        var computerID: String?
        /// The pairings of this phone from before.
        var oldPairings: Set<String> = []
        var cleanup: Task<Void, Never>?
    }

    private let server: RemoteControlServer
    private let account: String
    private let maker: ComputerKeyMaker
    private let answers = AsyncStream<Bool>.makeStream()
    private let work = Mutex(Work())
    private let earlier: ServerComputerPairing?
    private let cleanupTime: Duration
    private let cleanupPause: Duration

    /// - Parameters:
    ///   - earlier: The last try. Its cleanup ends before this try asks the same computer, so it cannot remove
    ///     the new pairing.
    ///   - cleanupTime: How long a computer can allow the phone after `cancel`. A code is valid for 5 minutes.
    init(
        server: RemoteControlServer, account: String, maker: ComputerKeyMaker,
        after earlier: ServerComputerPairing? = nil, cleanupTime: Duration = .seconds(5 * 60),
        cleanupPause: Duration = .seconds(5)
    ) {
        self.earlier = earlier
        self.cleanupTime = cleanupTime
        self.cleanupPause = cleanupPause
        self.server = server
        self.account = account
        self.maker = maker
    }

    func start(code: String) async throws -> PairingOffer {
        let (offers, found) = AsyncThrowingStream<PairingOffer, any Error>.makeStream()
        let task = Task {
            do {
                let computer = try await run(code: code) { found.yield($0) }
                found.finish()
                return computer
            } catch {
                found.finish(throwing: error)
                throw error
            }
        }
        let isCancelled = work.withLock {
            $0.task = task
            return $0.isCancelled
        }
        if isCancelled { task.cancel() }
        for try await offer in offers { return offer }
        throw CancellationError()
    }

    private func run(code: String, show: @escaping @Sendable (PairingOffer) -> Void) async throws -> SavedComputer {
        let old = Set(try await server.computers().compactMap(\.pairingID))
        work.withLock { $0.oldPairings = old }
        let device: (signer: any RemoteKeySigner, data: Data)
        let command: any ComputerCommandKey
        do {
            device = try maker.device(nil)
            command = try maker.command(nil)
        } catch {
            throw await SavedComputers.hasPasscode ? PairingFailure.notSaved : .noPasscode
        }
        let flow = PairingFlow(
            server: server, account: account, phoneName: await UIDevice.current.name,
            deviceKey: device.signer.publicKey, commandKey: command.publicKey)
        let paired = try await flow.run(code: code) { [self] computerID in
            await earlier?.endCleanup(of: computerID)
            work.withLock { $0.computerID = computerID }
        } compare: { [self] offer in
            show(PairingOffer(digits: offer.digits, needsConfirmation: offer.needsConfirmation))
            guard offer.needsConfirmation else { return nil }
            for await isSame in answers.stream {
                guard isSame else { throw RemoteControlError.digitsNotConfirmed }
                return true
            }
            throw CancellationError()
        }
        let name = try await name(of: paired.computerID)
        let keys = ComputerKeyData(
            computerKey: paired.computerKey, account: paired.account, deviceKey: device.data,
            commandKey: command.dataRepresentation)
        return SavedComputer(
            id: paired.computerID, name: name, keys: try JSONEncoder().encode(keys))
    }

    /// The server names a computer only for a phone that the computer allowed.
    private func name(of computerID: String) async throws -> String {
        while true {
            do {
                guard let computer = try await server.computers().first(where: { $0.id == computerID }) else {
                    throw RelayFailure.removed
                }
                return computer.name
            } catch RelayFailure.unreachable {
                // The pairing worked, and its result comes one time only. The caller sets the time limit.
                try await Task.sleep(for: .seconds(1))
            }
        }
    }

    func confirm(_ isSame: Bool) { answers.continuation.yield(isSame) }

    func waitForAllow() async throws -> SavedComputer {
        guard let task = work.withLock({ $0.task }) else { throw CancellationError() }
        return try await withTaskCancellationHandler {
            try await task.value
        } onCancel: {
            task.cancel()
        }
    }

    func cancel() {
        work.withLock {
            guard !$0.isCancelled else { return }
            $0.isCancelled = true
            guard let task = $0.task else { return }
            task.cancel()
            $0.cleanup = Task {
                _ = await task.result
                await removeLatePairing()
            }
        }
    }

    /// Looks again and again until the code of the computer ended, because the computer does not hear of `cancel`.
    private func removeLatePairing() async {
        guard work.withLock({ $0.computerID }) != nil else { return }
        let end = ContinuousClock.now + cleanupTime
        while !Task.isCancelled {
            // The time can also end while the app sleeps. Then one more look follows.
            let isLast = ContinuousClock.now >= end
            if await removeNewPairing() || isLast { return }
            try? await Task.sleep(for: cleanupPause)
        }
    }

    /// Ends the cleanup of this try and of the tries before it, for one computer. A computer has one open code,
    /// so it cannot allow these tries any more when it answers a new one.
    private func endCleanup(of computerID: String) async {
        let cleanup = work.withLock { $0.computerID == computerID ? $0.cleanup : nil }
        if let cleanup {
            cleanup.cancel()
            await cleanup.value
            // The cancel can also have ended a request.
            _ = await removeNewPairing()
        }
        await earlier?.endCleanup(of: computerID)
    }

    /// The computer can allow the phone before the phone knows it, or the phone cannot save the keys.
    /// Without its keys the new pairing has no use. The screen shows the first failure, also when this fails.
    ///
    /// - Returns: True when it removed the pairing.
    private func removeNewPairing() async -> Bool {
        let (computerID, old) = work.withLock { ($0.computerID, $0.oldPairings) }
        guard let computerID,
            let id = try? await server.computers().first(where: { $0.id == computerID })?.pairingID,
            !old.contains(id)
        else { return false }
        return (try? await server.removePairing(id)) != nil
    }

    /// The work after `cancel`.
    var cleanup: Task<Void, Never>? { work.withLock { $0.cleanup } }
}

/// The encrypted connection to one computer, over the best route.
@MainActor
final class RelayComputerConnection: ComputerConnection {
    private let client: RoutedRelay
    private let networks: AsyncStream<String?>
    private var networkTask: Task<Void, Never>?

    init(
        server: RemoteControlServer, keys: SavedComputers.Keys, routes: ComputerRouteStore,
        networks: AsyncStream<String?> = NetworkChanges.names(), save: @escaping @Sendable (RouteRecord) -> Void
    ) {
        let (paired, device, command) = (keys.paired, keys.device, keys.command)
        let identity = DirectIdentity(
            computerID: paired.computerID,
            phoneID: remotePhoneID(deviceKey: device.publicKey, commandKey: command.publicKey), deviceKey: device)
        self.networks = networks
        client = RoutedRelay(
            setup: RouteSetup(
                server: server.route(to: paired.computerID),
                makeDirect: { address, keyHash in
                    DirectRoute(socket: NetworkDirectSocket(address: address), keyHash: keyHash, identity: identity)
                },
                makeSession: { PairedRelaySession(computer: paired, deviceKey: device, commandKey: command) },
                save: save),
            record: routes.record(paired.computerID), isDirectOn: routes.isDirectOn(paired.computerID),
            mayUseLocalNetwork: routes.isLocalNetworkExplained)
    }

    var routes: (any ComputerRouting)? { client }

    func states() async -> AsyncStream<RelayState> { await client.states() }

    func chats() async -> AsyncThrowingStream<[ComputerChat], any Error> {
        let lists = client.chatLists()
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await list in lists { continuation.yield(list.map(ComputerChat.init)) }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func chat(_ id: String) -> (any ComputerChatLink<ChatTranscript>)? { RelayChatLink(client: client, chatID: id) }

    var relay: (any ComputerRelay)? { client }

    func policies() async -> AsyncStream<ComputerPolicy> { await client.policies() }

    func newChat(_ starts: ComputerNewChatStarts) -> (any ComputerNewChatLink)? {
        ComputerNewChatRelayLink(client: client, starts: starts)
    }

    func start() async {
        if networkTask == nil {
            networkTask = Task { [client, networks] in
                for await name in networks { await client.networkChanged(to: name) }
            }
        }
        await client.start()
    }

    func returnToFront() async { await client.enterForeground() }
    func leaveFront() async { await client.leaveForeground() }
    func enterBackground() async { await client.enterBackground() }

    func stop() async {
        networkTask?.cancel()
        await client.stop()
    }
}

extension RoutedRelay {
    fileprivate func policies() -> AsyncStream<ComputerPolicy> {
        let updates = limitUpdates()
        return AsyncStream { continuation in
            let task = Task {
                for await limits in updates { continuation.yield(ComputerPolicy(limits)) }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

/// One chat over the connection of its computer.
@MainActor
private final class RelayChatLink: ComputerChatLink {
    private let client: RoutedRelay
    private let session: ComputerChatSession<ComputerChatReducer>

    init(client: RoutedRelay, chatID: String) {
        self.client = client
        session = ComputerChatSession(
            relay: client, encoder: ComputerChatEncoder(chatID: chatID), reducer: ComputerChatReducer())
    }

    var relay: any ComputerRelay { client }

    func states() async -> AsyncStream<RelayState> { await client.states() }

    func policies() async -> AsyncStream<ComputerPolicy> { await client.policies() }

    func contents() async -> AsyncThrowingStream<ComputerChatContent<ChatTranscript>, any Error> {
        await session.contents()
    }

    func reload() async -> Int { await session.reload() }
    func send(_ action: ComputerChatAction) async throws -> Data? { try await session.send(action) }
    func command(for action: ComputerChatAction) throws -> RemoteCommand { try session.command(for: action) }
    func send(_ command: RemoteCommand) async throws -> Data? { try await session.send(command) }
    func isDone(_ command: RemoteCommand) async throws -> Bool { try await session.isDone(command) }
    func waitForLostTakeBack(_ action: ComputerChatAction, over relay: any ComputerRelay) async throws {
        try await session.waitForLostTakeBack(action, over: relay)
    }
    // The person is back on the screen, or wants a new try, and the open stream can be dead.
    func start() async { await client.enterForeground() }
}

/// The saved keys cannot be read any more, so the person must pair again.
@MainActor
private struct UnreadableConnection: ComputerConnection {
    var routes: (any ComputerRouting)? { nil }
    func states() async -> AsyncStream<RelayState> {
        AsyncStream { $0.yield(.stopped(.keyChanged)) }
    }
    func chats() async -> AsyncThrowingStream<[ComputerChat], any Error> { AsyncThrowingStream { $0.finish() } }
    func chat(_ id: String) -> (any ComputerChatLink<ChatTranscript>)? { nil }
    func newChat(_ starts: ComputerNewChatStarts) -> (any ComputerNewChatLink)? { nil }
    var relay: (any ComputerRelay)? { nil }
    func policies() async -> AsyncStream<ComputerPolicy> { AsyncStream { $0.finish() } }
    func start() async {}
    func returnToFront() async {}
    func leaveFront() async {}
    func enterBackground() async {}
    func stop() async {}
}

extension ComputerChat {
    init(_ chat: ComputerChatList.Chat) {
        let mark: Mark? =
            switch chat.state {
            case .idle: nil
            case .working: .working
            case .needsYou: .needsYou
            case .done: .done
            case .failed: .failed
            }
        self.init(id: chat.id, title: chat.title, mark: mark)
    }
}

extension ComputerServices {
    /// The real parts of one signed-in person.
    static func live(
        server: RemoteControlServer, account: SessionAccount, item: any TokenStore, maker: ComputerKeyMaker,
        defaults: UserDefaults = .standard
    ) -> ComputerServices {
        // The computer signs the email of its own sign-in as the account.
        let routes = ComputerRouteStore(defaults: defaults)
        let unanswered = UnansweredCommands(
            account: account.email, folder: .applicationSupportDirectory.appending(path: "UnansweredCommands"))
        let saved = SavedComputers(
            item: item, account: account.email, maker: maker, routes: routes, unanswered: unanswered)
        var last: ServerComputerPairing?
        return ComputerServices(
            directory: ServerComputerDirectory(server: server), store: saved, camera: SystemCameraPermission(),
            unlock: ComputerUnlock(key: saved), routeSettings: routes,
            makePairing: {
                let pairing = ServerComputerPairing(
                    server: server, account: account.email, maker: maker, after: last)
                last = pairing
                return pairing
            },
            connect: { computer in
                guard let keys = try? saved.keys(of: computer) else { return UnreadableConnection() }
                return RelayComputerConnection(server: server, keys: keys, routes: routes) { record in
                    Task { @MainActor in
                        // A late answer must not bring back what a removal or a new pairing deleted.
                        guard try saved.pairings().contains(computer) else { return }
                        routes.save(record, computer.id)
                    }
                }
            }, unanswered: unanswered)
    }
}
