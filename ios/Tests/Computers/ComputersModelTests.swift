import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct ComputersModelTests {
    let world = World()

    @Test func aPhoneWithNoPairingSeesOnlyTheName() async {
        world.add("c1", "Studio")
        let model = ComputersModel(services: world.services)
        await model.load()
        #expect(model.rows == [.init(id: "c1", name: "Studio", platform: nil, status: .notPaired)])
        #expect(model.select("c1") == nil)
    }

    @Test func showsTheStateOfPairedComputers() async {
        world.store.saved = [World.studio, SavedComputer(id: "c2", name: "Laptop", keys: Data())]
        world.add("c1", "Studio")
        world.add("c2", "Laptop", isOnline: false)
        world.add("c3", "No phone control", isOn: false)
        let model = ComputersModel(services: world.services)
        await model.load()
        #expect(
            model.rows == [
                .init(id: "c1", name: "Studio", platform: .windows, status: .online),
                .init(
                    id: "c2", name: "Laptop", platform: .windows,
                    status: .offline(lastSeen: Date(timeIntervalSince1970: 1))),
            ])
    }

    @Test func aPairedComputerWithPhoneControlOffCanBeRemoved() async {
        world.store.saved = [World.studio]
        world.add("c1", "Studio", isOn: false)
        world.add("c2", "Not paired", isOn: false)
        let model = ComputersModel(services: world.services)
        await model.load()
        #expect(model.rows == [])
        #expect(model.pairedRows.map(\.id) == ["c1"])
        #expect(model.pairedRows.first?.status == .offline(lastSeen: Date(timeIntervalSince1970: 1)))
        await model.remove("c1")
        #expect(world.directory.removed == ["c1"])
        #expect(model.pairedRows.isEmpty)
    }

    @Test func anErrorKeepsTheRows() async {
        world.add("c1", "Studio")
        let model = ComputersModel(services: world.services)
        await model.load()
        world.directory.error = URLError(.notConnectedToInternet)
        await model.load()
        #expect(model.rows?.count == 1)
        #expect(model.loadFailure == .unreachable)
        world.directory.error = nil
        await model.load()
        #expect(model.loadFailure == nil)
    }

    @Test func removeDeletesThePairingAndClosesTheConnection() async throws {
        world.store.saved = [World.studio]
        world.add("c1", "Studio")
        let model = ComputersModel(services: world.services)
        await model.load()
        await model.select("c1")?.open()
        world.directory.error = RelayFailure.unreachable
        await model.remove("c1")
        #expect(model.removeFailure == .unreachable)
        #expect(world.store.saved == [World.studio])

        world.directory.error = nil
        await model.remove("c1")
        #expect(model.removeFailure == nil)
        #expect(world.directory.removed == ["c1"])
        #expect(world.store.saved.isEmpty)
        #expect(model.current == nil)
        #expect(model.rows?.first?.status == .notPaired)
        let connection = try #require(world.connections.first)
        await eventually("closed") { connection.stops == 1 }
    }

    @Test func signOutDeletesAllKeysWithNoConnection() async throws {
        world.store.saved = [World.studio]
        world.directory.error = URLError(.notConnectedToInternet)
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        #expect(world.key.isOpen)
        try model.signOut()
        #expect(world.store.saved.isEmpty)
        #expect(!world.key.isOpen)
        #expect(model.current == nil)
        let connection = try #require(world.connections.first)
        await eventually("closed") { connection.stops == 1 }
    }

    @Test func openingAgainAsksOnlyAfterFiveMinutes() async {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        world.time += .seconds(299)
        await model.select("c1")?.open()
        #expect(world.key.questions == 1)
        world.time += .seconds(1)
        #expect(model.select("c1")?.access == .locked)
        await model.current?.open()
        #expect(world.key.questions == 2)
        #expect(world.connections.count == 1)
    }

    // MARK: Late answers

    private func computer(_ name: String) -> Computer {
        Computer(id: name, name: name, platform: .mac, isPhoneControlOn: true, isOnline: true, lastSeen: nil)
    }

    /// Starts two loads. Both wait for their gate.
    private func startTwoLoads(_ model: ComputersModel) async -> (old: Gate, new: Gate, all: [Task<Void, Never>]) {
        let old = Gate(), new = Gate()
        world.directory.listGates = [old, new]
        let first = Task { await model.load() }
        await old.isReached()
        let second = Task { await model.load() }
        await new.isReached()
        return (old, new, [first, second])
    }

    @Test func anOldListDoesNotReplaceANewList() async {
        let model = ComputersModel(services: world.services)
        let loads = await startTwoLoads(model)
        loads.new.open([computer("new")])
        await loads.all[1].value
        loads.old.open([computer("old")])
        await loads.all[0].value
        #expect(model.rows?.map(\.name) == ["new"])
    }

    @Test func anOldErrorDoesNotReplaceANewList() async {
        let model = ComputersModel(services: world.services)
        let loads = await startTwoLoads(model)
        loads.new.open([computer("new")])
        await loads.all[1].value
        loads.old.fail(RelayFailure.unreachable)
        await loads.all[0].value
        #expect(model.loadFailure == nil)
    }

    @Test func aCancelledLoadDoesNotHideAnOlderAnswer() async {
        let model = ComputersModel(services: world.services)
        let loads = await startTwoLoads(model)
        loads.new.fail(CancellationError())
        await loads.all[1].value
        loads.old.open([computer("old")])
        await loads.all[0].value
        #expect(model.rows?.map(\.name) == ["old"])
    }

    /// `URLSession` reports a cancel as an error of the connection.
    @Test func aCancelledRequestShowsNoError() async {
        world.directory.failsWhenCancelled = true
        let model = ComputersModel(services: world.services)
        let load = Task { await model.load() }
        load.cancel()
        await load.value
        #expect(model.loadFailure == nil)
    }

    @Test func aListAfterSignOutIsNotShown() async throws {
        let model = ComputersModel(services: world.services)
        let loads = await startTwoLoads(model)
        try model.signOut()
        loads.old.open([computer("old")])
        loads.new.fail(RelayFailure.unreachable)
        for load in loads.all { await load.value }
        #expect(model.rows == nil)
        #expect(model.loadFailure == nil)
    }

    @Test(arguments: [nil, RelayFailure.unreachable])
    func aRemoveThatEndsAfterSignOutChangesNothing(_ failure: RelayFailure?) async throws {
        world.store.saved = [World.studio]
        let gate = Gate()
        world.directory.removeGate = gate
        let model = ComputersModel(services: world.services)
        let remove = Task { await model.remove("c1") }
        await gate.isReached()
        try model.signOut()
        // The next account pairs the same computer.
        world.store.saved = [World.studio]
        if let failure { gate.fail(failure) } else { gate.open() }
        await remove.value
        #expect(world.store.saved == [World.studio])
        #expect(model.rows == nil)
        #expect(model.removeFailure == nil)
    }

    @Test(arguments: [true, false])
    func aFaceIDAnswerAfterTheComputerIsGoneConnectsNothing(_ signsOut: Bool) async throws {
        world.store.saved = [World.studio]
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let model = ComputersModel(services: world.services)
        let chats = try #require(model.select("c1"))
        let open = Task { await chats.open() }
        await gate.isReached()
        if signsOut { try model.signOut() } else { await model.remove("c1") }
        gate.open()
        await open.value
        #expect(chats.access == .locked)
        #expect(world.connections.isEmpty)
        #expect(!world.key.isOpen)
        world.key.gates = [:]
        await chats.open()
        await chats.retry()
        #expect(world.connections.isEmpty)
    }

    @Test func signOutHidesTheChatsOfTheOpenComputer() async throws {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        let chats = try #require(model.select("c1"))
        await chats.open()
        world.connections[0].list.continuation.yield([ComputerChat(id: "1", title: "Fix", mark: .done)])
        await eventually("list") { chats.chats?.count == 1 }
        try model.signOut()
        #expect(chats.chats == nil)
        #expect(chats.access == .locked)
    }

    @Test func anAllowAfterSignOutStoresNothing() async throws {
        let model = ComputersModel(services: world.services)
        let add = model.makeAddModel()
        add.typeCode()
        let submit = Task { await add.submit("A") }
        await eventually("digits") { if case .compare = add.step { true } else { false } }
        try model.signOut()
        world.pairing.allow(World.studio)
        await submit.value
        #expect(world.store.saved.isEmpty)
        #expect(world.pairing.cancels == 1)
    }

    @Test func theOldConnectionCannotDeleteANewPairing() async throws {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        let add = model.makeAddModel()
        add.typeCode()
        let submit = Task { await add.submit("A") }
        await eventually("digits") { if case .compare = add.step { true } else { false } }
        world.pairing.allow(World.studio)
        await submit.value
        world.connections[0].state.continuation.yield(.stopped(.removed))
        await eventually("closed") { world.connections[0].stops == 1 }
        #expect(world.store.saved == [World.studio])
        #expect(model.select("c1")?.access == .locked)
    }

    @Test func theEndOfTheLinkLocksButKeepsThePairings() async throws {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        #expect(world.key.isOpen)
        model.disconnect()
        #expect(!world.key.isOpen)
        #expect(model.current == nil)
        #expect(world.store.saved == [World.studio])
        await eventually("closed") { world.connections[0].stops == 1 }
    }

    @Test func aReturnToTheFrontTellsTheConnectionWithNoQuestion() async throws {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        // A question for Face ID makes the app inactive. The connection decides if its stream stays.
        model.leftFront()
        await model.returnedToFront()
        #expect(world.key.isOpen)
        #expect(world.connections.map(\.appChanges) == [["inactive", "front"]])
        #expect(world.key.questions == 1)
    }

    @Test func theConnectionGetsTheChangesOfTheAppInOrder() async throws {
        world.store.saved = [World.studio]
        let model = ComputersModel(services: world.services)
        await model.select("c1")?.open()
        model.leftFront()
        model.enteredBackground()
        await model.returnedToFront()
        #expect(world.connections[0].appChanges == ["inactive", "background", "front"])
    }

    @Test func aKnownComputerOpensWhileTheServerIsDown() async throws {
        world.store.saved = [World.studio]
        world.directory.error = URLError(.cannotConnectToHost)
        let model = ComputersModel(services: world.services)
        await model.load()
        #expect(model.loadFailure == .unreachable)
        #expect(model.rows == [.init(id: "c1", name: "Studio", platform: nil, status: .unknown)])
        await model.select("c1")?.open()
        #expect(world.connections.count == 1)
    }
}
