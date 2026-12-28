import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct ComputerPushRouteTests {
    let world = World()
    let computers: ComputersModel
    let route: ComputerPushRoute

    init() {
        world.store.saved = [World.studio, SavedComputer(id: "c2", name: "Laptop", keys: Data())]
        computers = ComputersModel(services: world.services)
        route = ComputerPushRoute(computers: computers)
    }

    private func target(_ computer: String = "c1", _ chat: String = "a", _ signal: String = "needs_you") throws
        -> ComputerPushTarget
    {
        try #require(ComputerPushTarget(userInfo: ["path": "/computers/\(computer)/chats/\(chat)", "signal": signal]))
    }

    @Test(arguments: ["needs_you", "done", "failed"])
    func opensTheChatAfterFaceID(_ signal: String) async throws {
        let target = try target("c1", "a", signal)
        world.key.during = { [world, route] in
            #expect(route.screen == .computer(id: "c1"))
            #expect(world.connections.isEmpty)
        }
        #expect(route.screen == nil)
        await route.open(target)
        #expect(route.screen == .chat(target))
        #expect(world.key.questions == 1)
        #expect(computers.current?.computer.name == "Studio")
        #expect(world.connections.count == 1)
    }

    @Test func aComputerThatIsOpenDoesNotAskAgain() async throws {
        await computers.select("c1")?.open()
        let target = try target()
        await route.open(target)
        #expect(route.screen == .chat(target))
        #expect(world.key.questions == 1)
        #expect(world.connections.count == 1)
    }

    @Test func aLockedPhoneAsksAgain() async throws {
        await route.open(try target())
        world.unlock.lock()
        world.key.error = .cancelled
        await route.open(try target("c1", "b"))
        #expect(route.screen == .computer(id: "c1"))
        #expect(world.key.questions == 2)
    }

    @Test func aLaterUnlockOnTheScreenOfTheComputerOpensTheChat() async throws {
        world.key.error = .cancelled
        let target = try target()
        await route.open(target)
        #expect(route.screen == .computer(id: "c1"))
        #expect(world.connections.isEmpty)
        world.key.error = nil
        await computers.current?.open()
        #expect(route.screen == .chat(target))
    }

    @Test func noPasscodeStaysOnTheComputer() async throws {
        world.key.error = .noPasscode
        await route.open(try target())
        #expect(route.screen == .computer(id: "c1"))
        #expect(computers.current?.access == .noPasscode)
    }

    @Test func anUnknownComputerAsksNothing() async throws {
        await route.open(try target("c9"))
        #expect(route.screen == .notPaired)
        #expect(world.key.questions == 0)
        #expect(world.connections.isEmpty)
    }

    @Test func aRemovedPairingLeavesTheChat() async throws {
        await route.open(try target())
        let connection = try #require(world.connections.last)
        connection.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { route.screen == .computer(id: "c1") }
        #expect(computers.current?.needsPairing == true)
        // The pairing is gone now, so the next tap says so.
        await route.open(try target())
        #expect(route.screen == .notPaired)
        #expect(world.key.questions == 1)
    }

    @Test func theLastTapWinsDuringOneQuestion() async throws {
        let gate = Gate()
        world.key.gates["c1"] = gate
        let first = Task { [route, target = try target("c1", "a")] in await route.open(target) }
        await gate.isReached()
        let second = try target("c1", "b")
        await route.open(second)
        #expect(route.screen == .computer(id: "c1"))
        gate.open()
        await first.value
        #expect(route.screen == .chat(second))
        #expect(world.key.questions == 1)
    }

    @Test func theLastTapWinsBetweenTwoComputers() async throws {
        let gate = Gate()
        world.key.gates["c1"] = gate
        let first = Task { [route, target = try target("c1", "a")] in await route.open(target) }
        await gate.isReached()
        let second = try target("c2", "b")
        await route.open(second)
        #expect(route.screen == .chat(second))
        gate.open()
        await first.value
        #expect(route.screen == .chat(second))
        #expect(computers.current?.computer.id == "c2")
        #expect(world.connections.count == 1)
    }

    @Test func theTitleComesFromTheListWhenItIsThere() async throws {
        let target = try target()
        await route.open(target)
        #expect(route.chat(target) == ComputerChat(id: "a", title: "", mark: nil))
        let listed = ComputerChat(id: "a", title: "Clean the build", mark: .needsYou)
        try #require(world.connections.last).list.continuation.yield([listed])
        await eventually("the list") { route.chat(target) == listed }
    }

    @Test func aTapInTheListEndsTheRoute() async throws {
        await route.open(try target())
        computers.select("c2")
        #expect(route.screen == nil)
    }

    @Test func aSignOutDuringTheQuestionOpensNothing() async throws {
        let gate = Gate()
        world.key.gates["c1"] = gate
        let tap = Task { [route, target = try target()] in await route.open(target) }
        await gate.isReached()
        try computers.signOut()
        gate.open()
        await tap.value
        #expect(route.screen == nil)
        #expect(world.connections.isEmpty)
        await route.open(try target())
        #expect(route.screen == .notPaired)
    }

    @Test func leavingTheScreenEndsTheRoute() async throws {
        await route.open(try target())
        route.close()
        #expect(route.screen == nil)
    }
}
