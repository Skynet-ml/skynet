import Foundation
import SkynetCore
import Testing

@testable import Skynet

private final class MemoryItem: TokenStore, @unchecked Sendable {
    var data: Data?
    func load() throws -> Data? { data }
    func save(_ data: Data) throws { self.data = data }
    func clear() throws { data = nil }
}

/// Loses the connection for the requests in `lost`. The list of computers is request 1.
/// With `isDelivered` the computer gets them, and only the answer is lost.
private actor WeakConnection: ChatRequestSender {
    let computer: SoftwareComputer
    let lost: Set<Int>
    let isDelivered: Bool
    private var count = 0

    init(_ computer: SoftwareComputer, lost: Set<Int>, isDelivered: Bool = false) {
        self.computer = computer
        self.lost = lost
        self.isDelivered = isDelivered
    }

    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        count += 1
        let isLost = lost.contains(count)
        if isLost, !isDelivered { throw URLError(.networkConnectionLost) }
        let answer = try await computer.send(request)
        if isLost { throw URLError(.networkConnectionLost) }
        return answer
    }
}

@MainActor
struct ServerComputersTests {
    private static let code = "00000000000000000000000000"
    private static let limits = """
        {"all_chats":true,"folders":[],"highest_mode":"supervised","groups":[],"session_approval":false}
        """

    private let computer: SoftwareComputer
    private let server: RemoteControlServer
    private let item = MemoryItem()
    private let defaults = UserDefaults.forOneTest()

    init() throws {
        computer = try SoftwareComputer(
            name: "Studio", account: "person@example.com", code: Self.code, limits: Self.limits
        ) { command, _ in
            #"{"snapshot":{"chats":[]}}"#
        }
        server = RemoteControlServer(requests: computer, streams: computer)
    }

    private func saved(_ account: String = "person@example.com") -> SavedComputers {
        SavedComputers(item: item, account: account, maker: .software, routes: ComputerRouteStore(defaults: defaults))
    }

    /// - Parameter cleanupTime: Zero is one look after a cancel.
    private func pairing(
        _ server: RemoteControlServer? = nil, after earlier: ServerComputerPairing? = nil,
        cleanupTime: Duration = .seconds(60)
    ) -> ServerComputerPairing {
        ServerComputerPairing(
            server: server ?? self.server, account: "person@example.com", maker: .software, after: earlier,
            cleanupTime: cleanupTime, cleanupPause: .milliseconds(10))
    }

    private func isPaired() async throws -> Bool? { try await server.computers().first?.isPaired }

    private func pair() async throws -> SavedComputer {
        let pairing = pairing()
        _ = try await pairing.start(code: Self.code)
        pairing.confirm(true)
        await computer.allow()
        return try await pairing.waitForAllow()
    }

    // MARK: Pairing

    @Test func aTypedCodePairsAfterThePersonComparesTheDigits() async throws {
        let pairing = pairing()
        let offer = try await pairing.start(code: Self.code)
        #expect(offer.digits.count == 6)
        #expect(offer.needsConfirmation)
        // The server tells the phone nothing but the name before "Allow".
        let row = try #require(try await server.computers().first)
        #expect(!row.isPaired && row.id == nil)
        pairing.confirm(true)
        await computer.allow()
        let result = try await pairing.waitForAllow()
        #expect(result.id == computer.id)
        #expect(result.name == "Studio")
        // The saved data opens the same phone again.
        #expect(try saved().keys(of: result).paired.computerID == computer.id)
    }

    @Test func otherDigitsEndThePairing() async throws {
        let pairing = pairing()
        _ = try await pairing.start(code: Self.code)
        pairing.confirm(false)
        await #expect(throws: RemoteControlError.digitsNotConfirmed) { try await pairing.waitForAllow() }
    }

    @Test func cancelEndsThePairing() async throws {
        let pairing = pairing()
        _ = try await pairing.start(code: Self.code)
        pairing.cancel()
        await #expect(throws: CancellationError.self) { try await pairing.waitForAllow() }
    }

    @Test func aLostConnectionAfterAllowKeepsThePairing() async throws {
        // Request 2 answers the offer of the computer, and request 3 asks for its name.
        let weak = RemoteControlServer(requests: WeakConnection(computer, lost: [3]), streams: computer)
        let pairing = pairing(weak)
        _ = try await pairing.start(code: Self.code)
        pairing.confirm(true)
        await computer.allow()
        #expect(try await pairing.waitForAllow().name == "Studio")
    }

    @Test func cancelAfterAllowRemovesTheNewPairing() async throws {
        let pairing = pairing()
        _ = try await pairing.start(code: Self.code)
        // The phone does not know yet that the computer allowed it.
        await computer.allow()
        #expect(try await server.computers().first?.isPaired == true)
        pairing.cancel()
        await pairing.cleanup?.value
        #expect(try await server.computers().first?.isPaired == false)
    }

    @Test func aPairingThatCannotBeSavedLeavesNothingOnTheServer() async throws {
        let store = FakeStore()
        store.saveError = CocoaError(.fileWriteUnknown)
        let pairing = pairing()
        let world = World()
        let model = AddComputerModel(
            services: ComputerServices(
                directory: world.directory, store: store, camera: world.camera, unlock: world.unlock,
                routeSettings: world.routeSettings, makePairing: { pairing }, connect: { _ in FakeComputerConnection() }))
        model.typeCode()
        let submit = Task { await model.submit(Self.code) }
        await eventually("digits") { if case .compare = model.step { true } else { false } }
        model.confirm(true)
        await computer.allow()
        await submit.value
        #expect(model.step == .failed(.notSaved))
        await pairing.cleanup?.value
        #expect(try await server.computers().first?.isPaired == false)
    }

    @Test func cancelBeforeAllowKeepsTheOldPairing() async throws {
        _ = try await pair()
        let old = try await server.computers().first?.pairingID
        let again = pairing(cleanupTime: .zero)
        _ = try await again.start(code: Self.code)
        again.cancel()
        await again.cleanup?.value
        #expect(old != nil)
        #expect(try await server.computers().first?.pairingID == old)
    }

    @Test func allowLongAfterACancelLeavesNoPairing() async throws {
        let pairing = pairing()
        _ = try await pairing.start(code: Self.code)
        pairing.cancel()
        // The first look at the server finds nothing.
        try await Task.sleep(for: .milliseconds(100))
        // The cleanup can remove it at any time from now.
        await computer.allow()
        await pairing.cleanup?.value
        #expect(try await isPaired() == false)
    }

    @Test func allowAfterALostRequestLeavesNoPairing() async throws {
        // Request 2 answers the offer. The computer gets it, but the phone does not hear that and shows no digits.
        let weak = RemoteControlServer(
            requests: WeakConnection(computer, lost: [2], isDelivered: true), streams: computer)
        let pairing = pairing(weak)
        await #expect(throws: RemoteControlError.expired) { try await pairing.start(code: Self.code) }
        pairing.cancel()
        // The cleanup can remove it at any time from now.
        await computer.allow()
        await pairing.cleanup?.value
        #expect(try await isPaired() == false)
    }

    @Test func theCleanupOfAnEarlierTryKeepsTheNewPairing() async throws {
        let first = pairing()
        _ = try await first.start(code: Self.code)
        first.cancel()
        let second = pairing(after: first)
        _ = try await second.start(code: Self.code)
        second.confirm(true)
        await computer.allow()
        _ = try await second.waitForAllow()
        await first.cleanup?.value
        #expect(try await isPaired() == true)
    }

    // MARK: Directory

    @Test func thePhoneSeesOnlyTheNameBeforeThePairing() async throws {
        let directory = ServerComputerDirectory(server: server)
        let before = try #require(try await directory.computers().first)
        #expect(before.name == "Studio")
        #expect(before.platform == nil && before.lastSeen == nil && !before.isOnline)
        await #expect(throws: RelayFailure.removed) { try await directory.remove(before.id) }

        _ = try await pair()
        let after = try #require(try await directory.computers().first)
        #expect(after.id == computer.id)
        #expect(after.platform == .mac)
        #expect(after.isOnline)
        let later = ServerComputerDirectory(server: server, now: { .now + 300 })
        #expect(try await later.computers().first?.isOnline == false)

        try await directory.remove(computer.id)
        #expect(try await directory.computers().first?.platform == nil)
    }

    // MARK: Saved keys

    @Test func theKeysStayOnThePhoneUntilTheyAreDeleted() async throws {
        let studio = try await pair()
        try saved().save(studio)
        #expect(try saved().pairings() == [studio])
        #expect(try saved("other@example.com").pairings().isEmpty)
        try saved().delete(studio.id)
        #expect(try saved().pairings().isEmpty)
        try saved().save(studio)
        try saved().deleteAll()
        #expect(item.data == nil)
    }

    @Test func theRoutesGoWithThePairing() async throws {
        let studio = try await pair()
        let routes = ComputerRouteStore(defaults: defaults)
        var record = RouteRecord()
        record.access = DirectAccess(
            addresses: [try #require(ComputerAddress(host: "192.168.1.5", port: 47100))], keyHash: Data([1]))
        let changes: [(SavedComputers) throws -> Void] = [
            { try $0.save(studio) }, { try $0.delete(studio.id) }, { try $0.deleteAll() },
        ]
        for change in changes {
            routes.save(record, studio.id)
            routes.setDirectOn(false, studio.id)
            try change(saved())
            #expect(routes.record(studio.id) == RouteRecord())
            #expect(routes.isDirectOn(studio.id))
        }
    }

    @Test func unlockOpensTheKeyAndLockEndsIt() async throws {
        let saved = saved()
        let studio = try await pair()
        try saved.save(studio)
        let key = try #require(try saved.keys(of: studio).command as? SoftwareCommandKey)
        await #expect(throws: UnlockFailure.cancelled) { try await key.signature(for: Data()) }
        // The lock before a question must not end the key that the question opens.
        saved.lock()
        try await saved.unlock(studio.id)
        #expect(await key.isOpen)
        #expect(try await !key.signature(for: Data()).isEmpty)
        saved.lock()
        for _ in 0..<1000 where await key.isOpen { await Task.yield() }
        #expect(await !key.isOpen)
    }

    @Test func aKeyThatDoesNotLoadNowKeepsItsPairing() async throws {
        let studio = try await pair()
        try saved().save(studio)
        let failing = ComputerKeyMaker(
            device: { _ in throw CocoaError(.fileReadUnknown) }, command: ComputerKeyMaker.software.command)
        let broken = SavedComputers(item: item, account: "person@example.com", maker: failing,
            routes: ComputerRouteStore(defaults: defaults))
        #expect(try broken.pairings().isEmpty)
        let laptop = SavedComputer(id: "laptop", name: "Laptop", keys: studio.keys)
        try broken.save(laptop)
        #expect(try saved().pairings() == [studio, laptop])
        try broken.delete(laptop.id)
        #expect(try saved().pairings() == [studio])
    }

    // MARK: Connection

    @Test func aPairedPhoneReadsTheChats() async throws {
        let studio = try await pair()
        let services = ComputerServices.live(
            server: server, account: SessionAccount(id: "1", email: "person@example.com", name: "Person"),
            item: item, maker: .software, defaults: defaults)
        let connection = services.connect(studio)
        let lists = await connection.chats()
        await connection.start()
        for try await list in lists {
            #expect(list.isEmpty)
            break
        }
        await connection.stop()
    }

    @Test func aPhoneReadsAChatAndApprovesItsCommand() async throws {
        let studio = try #require(ComputerFakeServer.make())
        let server = RemoteControlServer(requests: studio, streams: studio)
        let pairing = ServerComputerPairing(server: server, account: "person@example.com", maker: .software)
        _ = try await pairing.start(code: ComputerFakeServer.code)
        pairing.confirm(true)
        await studio.allow()
        let computer = try await pairing.waitForAllow()
        try saved().save(computer)
        let services = ComputerServices.live(
            server: server, account: SessionAccount(id: "1", email: "person@example.com", name: "Person"),
            item: item, maker: .software, defaults: defaults)
        let chats = ComputerChatsModel(computer: computer, services: services)
        let row = ComputerChat(id: "chat", title: "Clean the build", mark: .needsYou)
        #expect(chats.makeChat(row, hasConsent: true) == nil)
        await chats.open()
        await eventually("The page shows the route") {
            chats.routes?.routeKey == "mobile.computer_connection.route.server"
        }

        let model = try #require(chats.makeChat(row, hasConsent: true))
        model.open()
        await eventually("The approval and the limits arrive") {
            model.status?.approvals.isEmpty == false && model.obstacle == nil
        }
        let approval = try #require(model.status?.approvals.first)
        #expect(approval.command == ComputerFakeServer.command)
        #expect(model.folderName(approval) == "web")
        await model.approve(approval)
        await eventually("The computer goes on") {
            model.status?.approvals.isEmpty == true
                && model.transcript.map { String(describing: $0).contains("The build folder is gone.") } == true
        }
    }

    @Test func aPairingWithUnreadableKeysAsksToPairAgain() async throws {
        let services = ComputerServices.live(
            server: server, account: SessionAccount(id: "1", email: "person@example.com", name: "Person"),
            item: item, maker: .software, defaults: defaults)
        let connection = services.connect(SavedComputer(id: "c1", name: "Studio", keys: Data([1])))
        for await state in await connection.states() {
            #expect(state == .stopped(.keyChanged))
            break
        }
    }
}
