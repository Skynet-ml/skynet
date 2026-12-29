import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct ComputerChatsModelTests {
    let world = World()

    @Test func aChatChangesFromWorkingToNeedsYou() async throws {
        let (model, connection) = try await world.openStudio()
        #expect(model.computer.name == "Studio")
        connection.state.continuation.yield(.connected)
        connection.list.continuation.yield([ComputerChat(id: "1", title: "Fix", mark: .working)])
        await eventually("working") { model.chats?.first?.mark == .working }
        connection.list.continuation.yield([ComputerChat(id: "1", title: "Fix", mark: .needsYou)])
        await eventually("needs you") { model.chats?.first?.mark == .needsYou }
        await eventually("connected") { model.connection == .connected && connection.starts == 1 }
    }

    @Test(arguments: [(UnlockFailure.cancelled, ComputerChatsModel.Access.locked), (.noPasscode, .noPasscode)])
    func withNoFaceIDNothingOpens(_ failure: UnlockFailure, _ access: ComputerChatsModel.Access) async {
        world.key.error = failure
        let model = ComputerChatsModel(computer: World.studio, services: world.services)
        await model.open()
        #expect(model.access == access)
        #expect(world.connections.isEmpty)
    }

    @Test func theTerminalsShowOnlyWhileTheComputerAllowsThem() async throws {
        let (model, connection) = try await world.openStudio()
        let terminals = try #require(model.terminals)
        #expect(!terminals.isAllowed)
        func allow(_ groups: Set<ComputerCommandGroup>) {
            connection.limits.continuation.yield(
                ComputerPolicy(
                    highestMode: .supervised, supportedGroups: [.terminal], allowedGroups: groups,
                    folders: [.init(id: "f1", name: "web")]))
        }
        allow([.terminal])
        await eventually("allowed") { terminals.isAllowed && terminals.folders.map(\.id) == ["f1"] }
        allow([])
        await eventually("not allowed") { !terminals.isAllowed }
        allow([.terminal])
        await eventually("allowed again") { terminals.isAllowed }
        connection.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { !terminals.isAllowed }
        model.close()
        #expect(model.terminals == nil)
    }

    @Test func aReconnectAndAReturnToTheListDoNotAsk() async throws {
        let (model, connection) = try await world.openStudio()
        connection.state.continuation.yield(.waiting(.unreachable))
        await eventually("lost") { model.failure == .unreachable }
        world.time += .seconds(600)
        await model.retry()
        connection.state.continuation.yield(.connected)
        await eventually("connected") { model.connection == .connected }
        await model.open()
        #expect(world.key.questions == 1)
        #expect(world.connections.count == 1)
    }

    @Test func offlineKeepsTheListAndSaysSo() async throws {
        let (model, connection) = try await world.openStudio()
        connection.list.continuation.yield([])
        await eventually("empty") { model.chats == [] }
        connection.state.continuation.yield(.waiting(.offline))
        await eventually("offline") { model.failure == .offline }
        #expect(model.chats == [])
        #expect(!model.needsPairing)
    }

    @Test func aRemovedPhoneLosesTheContentAndThePairing() async throws {
        let (model, connection) = try await world.openStudio()
        connection.list.continuation.yield([ComputerChat(id: "1", title: "Fix", mark: .done)])
        await eventually("list") { model.chats?.count == 1 }
        connection.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { model.failure == .removed }
        #expect(model.chats == nil)
        #expect(model.needsPairing)
        #expect(world.store.saved.isEmpty)
    }

    @Test func aListAfterTheRemovalIsNotShown() async throws {
        let (model, connection) = try await world.openStudio()
        connection.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { model.failure == .removed }
        connection.list.continuation.yield([ComputerChat(id: "1", title: "Fix", mark: .done)])
        connection.list.continuation.finish()
        for _ in 0..<50 { await Task.yield() }
        #expect(model.chats == nil)
    }

    @Test func aChangedKeyAsksToPairAgain() async throws {
        let (model, connection) = try await world.openStudio()
        connection.state.continuation.yield(.stopped(.keyChanged))
        await eventually("changed") { model.failure == .keyChanged }
        #expect(model.needsPairing)
    }

    @Test(arguments: [RelayFailure.Side.phone, .computer])
    func anOldVersionNamesTheSide(_ side: RelayFailure.Side) async throws {
        let (model, connection) = try await world.openStudio()
        connection.state.continuation.yield(.stopped(.updateNeeded(side)))
        await eventually("old") { model.failure == .updateNeeded(side) }
        #expect(!model.needsPairing)
        #expect(model.failure?.textKey == "mobile.computers.error.update_\(side)")
    }

    @Test func aRefusedListCanBeLoadedAgain() async throws {
        let (model, connection) = try await world.openStudio()
        connection.list.continuation.finish(throwing: RelayFailure.refused(code: "not_allowed", reason: ""))
        await eventually("refused") { model.failure == .refused(code: "not_allowed", reason: "") }
        await model.retry()
        #expect(model.failure == nil)
        #expect(world.connections.count == 2)
        #expect(world.key.questions == 1)
    }

    /// The computer has one direct connection for this phone.
    @Test func theNextLinkStartsAfterTheEndOfTheLastOne() async throws {
        let (model, connection) = try await world.openStudio()
        let gate = Gate()
        connection.stopGate = gate
        connection.list.continuation.finish(throwing: RelayFailure.refused(code: "not_allowed", reason: ""))
        await eventually("refused") { model.failure != nil }
        await model.retry()
        await gate.isReached()
        let next = try #require(world.connections.last)
        for _ in 0..<50 { await Task.yield() }
        #expect(next.starts == 0)
        gate.open()
        await eventually("next link") { next.starts == 1 }
        #expect(connection.stops == 1)
    }
}

@MainActor
struct ComputerUnlockTests {
    let world = World()

    @Test func theKeyClosesAfterFiveMinutesWhileTheAppStaysOpen() async throws {
        try await world.unlock.unlock("c1")
        #expect(world.unlock.isOpen("c1"))
        #expect(world.key.isOpen)
        world.timer.continuation.yield()
        await eventually("closed") { !world.key.isOpen }
        #expect(!world.unlock.isOpen("c1"))
    }

    @Test func aSuspendedAppDoesNotKeepTheKeyOpen() async throws {
        try await world.unlock.unlock("c1")
        world.time += .seconds(300)
        #expect(!world.unlock.isOpen("c1"))
    }

    @Test func thePhoneLockClosesTheKey() async throws {
        try await world.unlock.unlock("c1")
        world.unlock.lock()
        #expect(!world.unlock.isOpen("c1"))
        #expect(!world.key.isOpen)
        try await world.unlock.unlock("c1")
        #expect(world.key.questions == 2)
    }

    @Test func aPhoneLockDuringTheQuestionWins() async {
        world.key.during = { [world] in world.unlock.lock() }
        await #expect(throws: UnlockFailure.cancelled) { try await world.unlock.unlock("c1") }
        #expect(!world.unlock.isOpen("c1"))
        #expect(!world.key.isOpen)
    }

    @Test func aLateAnswerForTheOldComputerDoesNotCloseTheNewKey() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let old = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        try await world.unlock.unlock("c2")
        gate.open()
        await #expect(throws: UnlockFailure.cancelled) { try await old.value }
        #expect(world.unlock.isOpen("c2"))
        #expect(world.key.isOpen)
    }

    @Test func aSecondCallWaitsForTheSameQuestion() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let first = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        let second = Task { try await world.unlock.unlock("c1") }
        for _ in 0..<50 { await Task.yield() }
        gate.open()
        try await first.value
        try await second.value
        #expect(world.key.questions == 1)
        #expect(world.unlock.isOpen("c1"))
    }

    @Test func aSecondCallSharesTheRefusalAndTheNextOneAsksAgain() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let first = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        let second = Task { try await world.unlock.unlock("c1") }
        for _ in 0..<50 { await Task.yield() }
        gate.fail(UnlockFailure.noPasscode)
        await #expect(throws: UnlockFailure.noPasscode) { try await first.value }
        await #expect(throws: UnlockFailure.noPasscode) { try await second.value }
        #expect(world.key.questions == 1)
        world.key.gates = [:]
        try await world.unlock.unlock("c1")
        #expect(world.key.questions == 2)
    }

    @Test func aLockEndsTheQuestionForAllCallsAndTheNextOneAsksAgain() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let first = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        let second = Task { try await world.unlock.unlock("c1") }
        for _ in 0..<50 { await Task.yield() }
        world.unlock.lock()
        world.key.gates = [:]
        try await world.unlock.unlock("c1")
        gate.open()
        await #expect(throws: UnlockFailure.cancelled) { try await first.value }
        await #expect(throws: UnlockFailure.cancelled) { try await second.value }
        #expect(world.key.questions == 2)
        #expect(world.unlock.isOpen("c1"))
        #expect(world.key.isOpen)
    }

    @Test func anotherComputerEndsTheQuestionForAllCalls() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let first = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        let second = Task { try await world.unlock.unlock("c1") }
        for _ in 0..<50 { await Task.yield() }
        try await world.unlock.unlock("c2")
        gate.open()
        await #expect(throws: UnlockFailure.cancelled) { try await first.value }
        await #expect(throws: UnlockFailure.cancelled) { try await second.value }
        #expect(world.unlock.isOpen("c2"))
        #expect(world.key.isOpen)
    }

    @Test func askAgainDoesNotShareAnOpenQuestion() async throws {
        let gate = Gate()
        world.key.gates = ["c1": gate]
        let reading = Task { try await world.unlock.unlock("c1") }
        await gate.isReached()
        world.key.gates = [:]
        try await world.unlock.askAgain("c1")
        gate.open()
        await #expect(throws: UnlockFailure.cancelled) { try await reading.value }
        #expect(world.key.questions == 2)
        #expect(world.unlock.isOpen("c1"))
    }

    @Test func anotherComputerAsksAgain() async throws {
        try await world.unlock.unlock("c1")
        try await world.unlock.unlock("c2")
        #expect(world.key.questions == 2)
        #expect(!world.unlock.isOpen("c1"))
    }
}
