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

    // MARK: A chat on the screen

    /// Shows the chat as the Chat tab does, and writes a draft in it.
    private func write(
        _ draft: String, in chat: String, of computer: String = "c1"
    ) async throws -> ComputerChatModel<ChatTranscript> {
        let chats = try #require(computers.select(computer))
        await chats.open()
        let connection = try #require(world.connections.last)
        for id in ["a", "b"] { connection.links[id] = SilentChatLink() }
        let model = try #require(chats.makeChat(row(chat), hasConsent: true))
        model.open()
        model.draft = draft
        return model
    }

    private func row(_ id: String) -> ComputerChat { ComputerChat(id: id, title: "Chat \(id)", mark: nil) }

    /// The pages that the Chat tab has after the tap: one change for the screen during Face ID, and one
    /// for the screen after it.
    private func tap(_ target: ComputerPushTarget, over pages: [ChatTabPage]) async -> [ChatTabPage] {
        var pages = pages
        world.key.during = { [route] in
            if let screen = route.screen { pages = route.show(screen, over: pages) }
        }
        await route.open(target)
        if let screen = route.screen { pages = route.show(screen, over: pages) }
        return pages
    }

    @Test(arguments: [nil, UnlockFailure.cancelled, .noPasscode])
    func aTapForTheChatOnTheScreenKeepsIt(_ error: UnlockFailure?) async throws {
        let model = try await write("half a text", in: "a")
        let pages: [ChatTabPage] = [.computer, .computerChat(row("a"))]
        // The phone was in the background.
        computers.enteredBackground()
        world.key.error = error
        #expect(await tap(try target("c1", "a"), over: pages) == pages)
        #expect(world.key.questions == 2)
        #expect(computers.current?.access == (error == nil ? .open : error == .noPasscode ? .noPasscode : .locked))
        #expect(model.draft == "half a text")
        #expect(!model.isClosed)
        // The tap has its answer, so a later unlock moves nothing.
        #expect(route.screen == nil)
    }

    @Test func aTapForTheChatOnTheScreenOfAnOpenComputerKeepsIt() async throws {
        _ = try await write("half a text", in: "a")
        let pages: [ChatTabPage] = [.computer, .computerChat(row("a"))]
        #expect(await tap(try target("c1", "a"), over: pages) == pages)
        #expect(world.key.questions == 1)
    }

    @Test(arguments: [nil, UnlockFailure.cancelled])
    func aTapForAnotherChatKeepsTheDraftOfThisOne(_ error: UnlockFailure?) async throws {
        var model: ComputerChatModel<ChatTranscript>? = try await write("half a text", in: "a")
        let files = FakeFiles()
        files.mediaIDs = ["m1"]
        model?.panels.context.draftFiles = files
        computers.enteredBackground()
        world.key.error = error
        let pages = await tap(try target("c1", "b"), over: [.computer, .computerChat(row("a"))])
        // The screen of the chat goes away with its model.
        model = nil
        if error == nil {
            #expect(pages == [.computer, .computerChat(ComputerChat(id: "b", title: "", mark: nil))])
        } else {
            #expect(pages == [.computer])
            world.key.error = nil
            await computers.current?.open()
        }
        let again = try #require(computers.current?.makeChat(row("a"), hasConsent: true))
        #expect(again.draft == "half a text")
        #expect(again.panels.context.draftFiles?.mediaIDs == ["m1"])
    }

    @Test func aChatWithNothingUnsentStartsAgain() async throws {
        let model = try await write("", in: "a")
        _ = await tap(try target("c1", "b"), over: [.computer, .computerChat(row("a"))])
        #expect(computers.current?.makeChat(row("a"), hasConsent: true) !== model)
    }

    @Test func aRemovedPairingForgetsTheDraft() async throws {
        let model = try await write("half a text", in: "a")
        _ = await tap(try target("c1", "b"), over: [.computer, .computerChat(row("a"))])
        try #require(world.connections.last).state.continuation.yield(.stopped(.removed))
        await eventually("the model is closed") { model.isClosed && model.draft.isEmpty }
    }

    @Test func theSameChatIDOnAnotherComputerIsAnotherChat() async throws {
        _ = try await write("half a text", in: "a", of: "c2")
        let pages = await tap(try target("c1", "a"), over: [.computer, .computerChat(row("a"))])
        #expect(pages == [.computer, .computerChat(ComputerChat(id: "a", title: "", mark: nil))])
    }

    @Test func aRemovedPairingShowsTheComputerInPlaceOfTheChat() async throws {
        let model = try await write("half a text", in: "a")
        let pages: [ChatTabPage] = [.computer, .computerChat(row("a"))]
        let gate = Gate()
        computers.enteredBackground()
        world.key.gates["c1"] = gate
        let tap = Task { [route, target = try target()] in await route.open(target) }
        await gate.isReached()
        try #require(world.connections.last).state.continuation.yield(.stopped(.removed))
        await eventually("removed") { computers.current?.needsPairing == true }
        #expect(route.show(try #require(route.screen), over: pages) == [.computer])
        gate.open()
        await tap.value
        withExtendedLifetime(model) {}
    }
}

/// A chat that says nothing.
@MainActor
private final class SilentChatLink: ComputerChatLink {
    let relay: any ComputerRelay = NoRelay()

    func states() async -> AsyncStream<RelayState> { AsyncStream { _ in } }
    func policies() async -> AsyncStream<ComputerPolicy> { AsyncStream { _ in } }
    func contents() async -> AsyncThrowingStream<ComputerChatContent<ChatTranscript>, any Error> {
        AsyncThrowingStream { _ in }
    }
    func reload() async -> Int { 1 }
    func send(_ action: ComputerChatAction) async throws {}
    func start() async {}
}
