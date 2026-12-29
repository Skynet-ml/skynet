import Foundation
import SkynetCore

@testable import Skynet

struct NoRelay: ComputerRelay {
    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data { throw RelayFailure.unreachable }
    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}

@MainActor
final class FakeChatLink: ComputerChatLink {
    typealias Contents = AsyncThrowingStream<ComputerChatContent<[String]>, any Error>

    let relay: any ComputerRelay = NoRelay()
    let state = AsyncStream<RelayState>.makeStream()
    let policy = AsyncStream<ComputerPolicy>.makeStream()
    private var content: Contents.Continuation?
    private(set) var load = 1
    private(set) var opens = 0
    private(set) var reloads = 0
    private(set) var starts = 0
    private(set) var sent: [ComputerChatAction] = []
    /// Throws these for the next answers, one for each command.
    var errors: [any Error] = []
    /// The answer of the computer to each command.
    var answer: Data?
    /// How a take-back with a lost answer ended. Nothing is a success.
    let takeBackEnd = AsyncStream<RelayFailure?>.makeStream()
    private(set) var takeBackWaits = 0
    /// Holds the answers of the next commands, and the numbers of the next reloads.
    var sendGates: [Gate] = []
    var reloadGates: [Gate] = []

    func states() async -> AsyncStream<RelayState> { state.stream }
    func policies() async -> AsyncStream<ComputerPolicy> { policy.stream }
    func contents() async -> Contents {
        opens += 1
        let (stream, continuation) = Contents.makeStream()
        content = continuation
        return stream
    }
    func reload() async -> Int {
        reloads += 1
        load += 1
        let number = load
        if !reloadGates.isEmpty { _ = try? await reloadGates.removeFirst().wait() }
        return number
    }
    func send(_ action: ComputerChatAction) async throws -> Data? {
        sent.append(action)
        if !sendGates.isEmpty { _ = try await sendGates.removeFirst().wait() }
        if !errors.isEmpty { throw errors.removeFirst() }
        return answer
    }
    /// The commands of texts, in the order of their sends.
    private(set) var commands: [RemoteCommand] = []
    private var actions: [String: ComputerChatAction] = [:]
    /// Runs before each text goes.
    var onCommand: () -> Void = {}
    /// The state of each command that the phone asks about. Nobody knows the next ones.
    var ends: [Result<Bool, RelayFailure>] = []
    private(set) var asked: [String] = []
    /// Holds the next answers about a state, as a command that still runs does.
    var endGates: [Gate] = []

    func command(for action: ComputerChatAction) throws -> RemoteCommand {
        let command = try ComputerChatEncoder(chatID: "chat").command(for: action)
        actions[command.id] = action
        return command
    }
    func send(_ command: RemoteCommand) async throws -> Data? {
        onCommand()
        commands.append(command)
        return try await send(actions[command.id] ?? .compact)
    }
    func isDone(_ command: RemoteCommand) async throws -> Bool {
        asked.append(command.id)
        if !endGates.isEmpty { _ = try await endGates.removeFirst().wait() }
        return ends.isEmpty ? false : try ends.removeFirst().get()
    }
    func waitForLostTakeBack(_ action: ComputerChatAction, over relay: any ComputerRelay) async throws {
        takeBackWaits += 1
        for await failure in takeBackEnd.stream {
            if let failure { throw failure }
            return
        }
        throw CancellationError()
    }
    func start() async { starts += 1 }

    func write(_ transcript: [String], _ status: ComputerChatStatus, load: Int? = nil) {
        content?.yield(ComputerChatContent(load: load ?? self.load, transcript: transcript, status: status))
    }
    func fail(_ failure: RelayFailure) { content?.finish(throwing: failure) }
}

@MainActor
final class FakePanel: ComputerPanelEntry {
    let context: ComputerPanelContext
    var badge = 0
    var changes = 0
    var items: [String] = []
    var folderIDs: [String?] = []

    init(context: ComputerPanelContext) { self.context = context }
    func contextChanged() { changes += 1 }
    func show(_ item: String, in folderID: String?) {
        items.append(item)
        folderIDs.append(folderID)
    }
}

@MainActor
final class FakeFiles: ComputerDraftFiles {
    var mediaIDs: [String] = []
    var names: [String] = []
    var isReady = true
    var isImageUnseen = false
    func hasUnseenImage() async -> Bool { isImageUnseen }
    var room = 10
    func hasRoom(for count: Int) -> Bool { count <= room }
    func add(mediaIDs: [String], names: [String]) {
        self.mediaIDs += mediaIDs
        self.names += names
    }
    func remove(mediaIDs sent: [String]) { mediaIDs.removeAll { sent.contains($0) } }
    /// The files that the computer does not have.
    var missing: [String] = []
    func removeMissing(mediaIDs sent: [String]) { remove(mediaIDs: sent.filter(missing.contains)) }
}
