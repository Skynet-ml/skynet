import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
final class FakeStore: ComputerPairingStore {
    var saved: [SavedComputer] = []
    var saveError: (any Error)?

    func pairings() throws -> [SavedComputer] { saved }
    func save(_ computer: SavedComputer) throws {
        if let saveError { throw saveError }
        saved.removeAll { $0.id == computer.id }
        saved.append(computer)
    }
    func delete(_ computerID: String) throws { saved.removeAll { $0.id == computerID } }
    func deleteAll() throws { saved = [] }
}

/// One answer that a test sends later.
final class Gate: Sendable {
    private let answer = AsyncThrowingStream<[Computer], any Error>.makeStream()
    private let waiting = AsyncStream<Void>.makeStream()

    func wait() async throws -> [Computer] {
        waiting.continuation.yield()
        for try await list in answer.stream { return list }
        return []
    }
    /// Returns when a call waits here.
    func isReached() async { for await _ in waiting.stream { return } }
    func open(_ list: [Computer] = []) { answer.continuation.yield(list) }
    func fail(_ error: any Error) { answer.continuation.finish(throwing: error) }
}

final class FakeDirectory: ComputerDirectory, @unchecked Sendable {
    var list: [Computer] = []
    var error: (any Error)?
    var removed: [String] = []
    /// Holds call number n of `computers`, and each `remove`, until its gate opens.
    var listGates: [Gate] = []
    var removeGate: Gate?

    func computers() async throws -> [Computer] {
        if !listGates.isEmpty { return try await listGates.removeFirst().wait() }
        if let error { throw error }
        return list
    }
    func remove(_ computerID: String) async throws {
        _ = try await removeGate?.wait()
        if let error { throw error }
        removed.append(computerID)
    }
}

final class FakePairing: ComputerPairing, @unchecked Sendable {
    var startError: (any Error)?
    var codes: [String] = []
    var cancels = 0
    var needsConfirmation = false
    var answers: [Bool] = []
    private let answer = AsyncThrowingStream<SavedComputer, any Error>.makeStream()

    func start(code: String) async throws -> PairingOffer {
        codes.append(code)
        if let startError { throw startError }
        return PairingOffer(computerName: "Studio", digits: "012345", needsConfirmation: needsConfirmation)
    }
    func confirm(_ isSame: Bool) { answers.append(isSame) }
    func waitForAllow() async throws -> SavedComputer {
        for try await computer in answer.stream { return computer }
        throw CancellationError()
    }
    func allow(_ computer: SavedComputer) { answer.continuation.yield(computer) }
    func fail(_ error: any Error) { answer.continuation.finish(throwing: error) }
    func cancel() { cancels += 1 }
}

@MainActor
final class FakeCamera: CameraPermission {
    var isAllowed = true
    var requests = 0
    var gate: Gate?
    func request() async -> Bool {
        requests += 1
        _ = try? await gate?.wait()
        return isAllowed
    }
}

@MainActor
final class FakeKey: ComputerKeyUnlocking {
    var error: UnlockFailure?
    var questions = 0
    var isOpen = false
    var during: () -> Void = {}
    /// Holds the question for one computer.
    var gates: [String: Gate] = [:]

    func unlock(_ computerID: String) async throws {
        questions += 1
        during()
        _ = try await gates[computerID]?.wait()
        if let error { throw error }
        isOpen = true
    }
    func lock() { isOpen = false }
}

@MainActor
final class FakeComputerConnection: ComputerConnection {
    let routing = FakeRouting()
    var routes: (any ComputerRouting)? { routing }
    let state = AsyncStream<RelayState>.makeStream()
    let list = AsyncThrowingStream<[ComputerChat], any Error>.makeStream()
    var starts = 0
    var stops = 0
    var returns: Int { appChanges.filter { $0 == "front" }.count }
    var appChanges: [String] = []

    func states() async -> AsyncStream<RelayState> { state.stream }
    func chats() async -> AsyncThrowingStream<[ComputerChat], any Error> { list.stream }
    /// The chats that this connection can read.
    var links: [String: any ComputerChatLink<ChatTranscript>] = [:]
    func chat(_ id: String) -> (any ComputerChatLink<ChatTranscript>)? { links[id] }
    func start() async { starts += 1 }
    var stopGate: Gate?
    func stop() async {
        _ = try? await stopGate?.wait()
        stops += 1
    }
    func returnToFront() async { appChanges.append("front") }
    func leaveFront() async { appChanges.append("inactive") }
    func enterBackground() async {
        // A slow change must not end after the next one.
        for _ in 0..<20 { await Task.yield() }
        appChanges.append("background")
    }
}

/// All fakes together. Time moves only with `time`.
@MainActor
final class World {
    let store = FakeStore()
    let directory = FakeDirectory()
    let pairing = FakePairing()
    let camera = FakeCamera()
    let key = FakeKey()
    let timer = AsyncStream<Void>.makeStream()
    var connections: [FakeComputerConnection] = []
    let routeSettings = ComputerRouteStore(defaults: .forOneTest())
    var time = ContinuousClock.now

    private(set) lazy var unlock = ComputerUnlock(
        key: key, now: { [unowned self] in time },
        sleep: { [timer] _ in
            for await _ in timer.stream { return }
            // The end of one timer ends the stream. The next timer must not run out because of that.
            try await Task.sleep(for: .seconds(3600))
        })

    private(set) lazy var services = ComputerServices(
        directory: directory, store: store, camera: camera, unlock: unlock,
        routeSettings: routeSettings,
        makePairing: { [unowned self] in pairing },
        connect: { [unowned self] _ in
            let connection = FakeComputerConnection()
            connections.append(connection)
            return connection
        })

    static let studio = SavedComputer(id: "c1", name: "Studio", keys: Data([1]))

    func add(_ id: String, _ name: String, isOn: Bool = true, isOnline: Bool = true) {
        directory.list.append(
            Computer(
                id: id, name: name, platform: .windows, isPhoneControlOn: isOn, isOnline: isOnline,
                lastSeen: Date(timeIntervalSince1970: 1)))
    }

    /// Opens the paired computer with an answer to Face ID.
    func openStudio() async throws -> (ComputerChatsModel, FakeComputerConnection) {
        store.saved = [Self.studio]
        let chats = ComputerChatsModel(computer: Self.studio, services: services)
        await chats.open()
        return (chats, try #require(connections.last))
    }
}

extension UserDefaults {
    /// Empty defaults that no other test reads.
    static func forOneTest() -> UserDefaults { UserDefaults(suiteName: "test-\(UUID().uuidString)")! }
}

/// Waits until a condition is true. A test fails after 5 seconds.
@MainActor
func eventually(
    _ comment: Comment, sourceLocation: SourceLocation = #_sourceLocation, _ condition: () -> Bool
) async {
    let end = ContinuousClock.now.advanced(by: .seconds(5))
    while ContinuousClock.now < end {
        if condition() { return }
        try? await Task.sleep(for: .milliseconds(1))
    }
    Issue.record(comment, sourceLocation: sourceLocation)
}
