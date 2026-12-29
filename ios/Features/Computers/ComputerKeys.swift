import Foundation
import LocalAuthentication
import SkynetCore
import SkynetUI

/// The key that signs commands. The person opens it with Face ID or the passcode.
protocol ComputerCommandKey: RemoteKeySigner {
    var dataRepresentation: Data { get }
    func open(reason: String) async throws
    func end() async
}

extension SecureEnclaveCommandKey: ComputerCommandKey {}

/// Makes the two keys of a pairing, or reads saved ones.
struct ComputerKeyMaker: Sendable {
    let device: @Sendable (_ saved: Data?) throws -> (signer: any RemoteKeySigner, data: Data)
    let command: @Sendable (_ saved: Data?) throws -> any ComputerCommandKey

    static let secureEnclave = ComputerKeyMaker(
        device: { saved in
            let key = try saved.map(SecureEnclaveDeviceKey.init(dataRepresentation:)) ?? SecureEnclaveDeviceKey()
            return (key, key.dataRepresentation)
        },
        command: { saved in
            try saved.map(SecureEnclaveCommandKey.init(dataRepresentation:)) ?? SecureEnclaveCommandKey()
        })
}

/// What `SavedComputer.keys` holds. The Secure Enclave encrypts both key fields.
struct ComputerKeyData: Codable {
    let computerKey: Data
    let account: String
    let deviceKey: Data
    let commandKey: Data
}

/// Keeps the pairings of one account in one Keychain item, and holds their command keys.
@MainActor
final class SavedComputers: ComputerPairingStore, ComputerKeyUnlocking {
    struct Keys {
        let paired: SkynetCore.PairedComputer
        let device: any RemoteKeySigner
        let command: any ComputerCommandKey
    }

    private let item: any TokenStore
    private let account: String
    private let maker: ComputerKeyMaker
    private let routes: ComputerRouteStore
    /// The texts for these computers. They end with the pairing.
    private let unanswered: UnansweredCommands
    /// A connection signs with the same key object that the person opened.
    private var loaded: [String: (data: Data, keys: Keys)] = [:]
    private var ending: Task<Void, Never>?

    /// - Parameter item: It must not be the item of the session.
    init(
        item: any TokenStore, account: String, maker: ComputerKeyMaker, routes: ComputerRouteStore,
        unanswered: UnansweredCommands = UnansweredCommands()
    ) {
        self.unanswered = unanswered
        self.item = item
        self.routes = routes
        self.account = account
        self.maker = maker
    }

    /// Without the pairings of another account, and without keys that this phone cannot read.
    func pairings() throws -> [SavedComputer] {
        try stored().filter { (try? keys(of: $0)) != nil }
    }

    /// Also with keys that this phone cannot read now. A change of one pairing must not erase them.
    private func stored() throws -> [SavedComputer] {
        guard let data = try item.load() else { return [] }
        return ((try? JSONDecoder().decode([SavedComputer].self, from: data)) ?? [])
            .filter { (try? JSONDecoder().decode(ComputerKeyData.self, from: $0.keys))?.account == account }
    }

    func save(_ computer: SavedComputer) throws {
        try write(try stored().filter { $0.id != computer.id } + [computer])
        // The routes belong to the pairing before this one.
        routes.delete(computer.id)
        unanswered.delete(computer.id)
    }

    func delete(_ computerID: String) throws {
        unanswered.delete(computerID)
        try write(try stored().filter { $0.id != computerID })
        loaded[computerID] = nil
        routes.delete(computerID)
    }

    func deleteAll() throws {
        loaded = [:]
        routes.deleteAll()
        unanswered.deleteAll()
        try item.clear()
    }

    private func write(_ computers: [SavedComputer]) throws {
        try item.save(try JSONEncoder().encode(computers))
    }

    func keys(of computer: SavedComputer) throws -> Keys {
        if let saved = loaded[computer.id], saved.data == computer.keys { return saved.keys }
        let data = try JSONDecoder().decode(ComputerKeyData.self, from: computer.keys)
        guard data.account == account else { throw RemoteControlError.wrongAccount }
        let keys = Keys(
            paired: SkynetCore.PairedComputer(
                computerID: computer.id, computerKey: data.computerKey, account: data.account),
            device: try maker.device(data.deviceKey).signer,
            command: try maker.command(data.commandKey))
        loaded[computer.id] = (computer.keys, keys)
        return keys
    }

    // MARK: Face ID

    func unlock(_ computerID: String) async throws {
        // An older `lock` must not end the new question.
        await ending?.value
        guard let computer = try? pairings().first(where: { $0.id == computerID }),
            let key = try? keys(of: computer).command
        else { throw UnlockFailure.cancelled }
        do {
            try await key.open(reason: Localized.text("mobile.computers.unlock_reason"))
        } catch {
            throw Self.hasPasscode ? UnlockFailure.cancelled : .noPasscode
        }
    }

    func lock() {
        let keys = loaded.values.map(\.keys.command)
        ending = Task { [ending] in
            await ending?.value
            for key in keys { await key.end() }
        }
    }

    static var hasPasscode: Bool { LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) }
}
