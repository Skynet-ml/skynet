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
        world.store.saved = [World.studio, PairedComputer(id: "c2", name: "Laptop", keys: Data())]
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
}
