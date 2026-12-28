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
    private let server: RemoteControlServer
    private let account: String
    private let maker: ComputerKeyMaker
    private let answers = AsyncStream<Bool>.makeStream()
    private let work = Mutex<(task: Task<SavedComputer, any Error>?, isCancelled: Bool)>((nil, false))

    init(server: RemoteControlServer, account: String, maker: ComputerKeyMaker) {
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
        let (names, named) = AsyncStream<String>.makeStream()
        let paired = try await flow.run(code: code) { [server, answers] offer in
            let name: String
            do {
                let computers = try await server.computers()
                guard let computer = computers.first(where: { $0.id == offer.computerID }) else {
                    throw RelayFailure.removed
                }
                name = computer.name
            } catch {
                // The flow waits for a new stream after its own connection error, but the digits come one time only.
                throw PairingFailure(error)
            }
            named.yield(name)
            show(
                PairingOffer(
                    computerName: name, digits: offer.digits, needsConfirmation: offer.needsConfirmation))
            guard offer.needsConfirmation else { return nil }
            for await isSame in answers.stream {
                guard isSame else { throw RemoteControlError.digitsNotConfirmed }
                return true
            }
            throw CancellationError()
        }
        named.finish()
        let keys = ComputerKeyData(
            computerKey: paired.computerKey, account: paired.account, deviceKey: device.data,
            commandKey: command.dataRepresentation)
        return SavedComputer(
            id: paired.computerID, name: await names.first { _ in true } ?? "",
            keys: try JSONEncoder().encode(keys))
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
            $0.isCancelled = true
            $0.task?.cancel()
        }
    }
}

/// The encrypted connection to one computer.
@MainActor
final class RelayComputerConnection: ComputerConnection {
    private let client: RelayClient

    init(server: RemoteControlServer, keys: SavedComputers.Keys) {
        let (paired, device, command) = (keys.paired, keys.device, keys.command)
        client = RelayClient(route: server.route(to: paired.computerID)) {
            PairedRelaySession(computer: paired, deviceKey: device, commandKey: command)
        }
    }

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

    func start() async { await client.start() }
    func returnToFront() async { await client.start(isNewNetwork: true) }
    func stop() async { await client.stop() }
}

extension RelayClient {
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
    private let client: RelayClient
    private let session: ComputerChatSession<ComputerChatReducer>

    init(client: RelayClient, chatID: String) {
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
    func send(_ action: ComputerChatAction) async throws { try await session.send(action) }
    // The person is back on the screen, or wants a new try, and the open stream can be dead.
    func start() async { await client.start(isNewNetwork: true) }
}

/// The saved keys cannot be read any more, so the person must pair again.
@MainActor
private struct UnreadableConnection: ComputerConnection {
    func states() async -> AsyncStream<RelayState> {
        AsyncStream { $0.yield(.stopped(.keyChanged)) }
    }
    func chats() async -> AsyncThrowingStream<[ComputerChat], any Error> { AsyncThrowingStream { $0.finish() } }
    func chat(_ id: String) -> (any ComputerChatLink<ChatTranscript>)? { nil }
    var relay: (any ComputerRelay)? { nil }
    func policies() async -> AsyncStream<ComputerPolicy> { AsyncStream { $0.finish() } }
    func start() async {}
    func returnToFront() async {}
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
        server: RemoteControlServer, account: SessionAccount, item: any TokenStore, maker: ComputerKeyMaker
    ) -> ComputerServices {
        // The computer signs the email of its own sign-in as the account.
        let saved = SavedComputers(item: item, account: account.email, maker: maker)
        return ComputerServices(
            directory: ServerComputerDirectory(server: server), store: saved, camera: SystemCameraPermission(),
            unlock: ComputerUnlock(key: saved),
            makePairing: { ServerComputerPairing(server: server, account: account.email, maker: maker) },
            connect: { computer in
                guard let keys = try? saved.keys(of: computer) else { return UnreadableConnection() }
                return RelayComputerConnection(server: server, keys: keys)
            })
    }
}
