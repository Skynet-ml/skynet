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

    // MARK: The notice of a push

    /// The first content of a chat with no request. The request of the push has an answer.
    private func firstContent(_ chat: String = "a") throws -> ComputerChatNotice? {
        let status = ComputerChatStatus(mode: .supervised)
        return route.notice(for: status, in: chat, of: try #require(computers.current))
    }

    /// Goes back one level and opens the same chat from the list.
    private func openAgain(_ pages: [ChatTabPage]) {
        route.pagesChanged([.computer])
        route.pagesChanged(pages)
    }

    @Test func onlyTheFirstContentUsesThePush() async throws {
        let pages = await tap(try target(), over: [])
        route.pagesChanged(pages)
        #expect(try firstContent() == .requestClosed)
        #expect(try firstContent() == nil)
        openAgain(pages)
        #expect(try firstContent() == nil)
        // A new push for the same chat has its own notice.
        route.pagesChanged([.computer])
        route.pagesChanged(await tap(try target(), over: [.computer]))
        #expect(try firstContent() == .requestClosed)
    }

    @Test func aPushEndsWhenItsChatLeavesBeforeTheContent() async throws {
        let pages = await tap(try target(), over: [])
        route.pagesChanged(pages)
        openAgain(pages)
        #expect(try firstContent() == nil)
    }

    @Test func aPushForTheChatOnTheScreenSaysNothingLater() async throws {
        _ = try await write("", in: "a")
        let pages = await tap(try target(), over: [.computer, .computerChat(row("a"))])
        openAgain(pages)
        #expect(try firstContent() == nil)
    }

    @Test func aPushThatWaitsForTheUnlockKeepsItsNotice() async throws {
        world.key.error = .cancelled
        let pages = await tap(try target(), over: [])
        #expect(pages == [.computer])
        route.pagesChanged(pages)
        world.key.error = nil
        await computers.current?.open()
        route.pagesChanged(route.show(try #require(route.screen), over: pages))
        #expect(try firstContent() == .requestClosed)
    }

    @Test func leavingTheComputerBeforeTheUnlockEndsThePush() async throws {
        world.key.error = .cancelled
        route.pagesChanged(await tap(try target(), over: []))
        route.pagesChanged([])
        world.key.error = nil
        await computers.current?.open()
        #expect(route.screen == nil)
    }

    @Test func onlyTheChatOfThePushUsesIt() async throws {
        await computers.select("c2")?.open()
        let other = try #require(computers.current)
        route.pagesChanged(await tap(try target(), over: []))
        #expect(route.notice(for: ComputerChatStatus(mode: .supervised), in: "a", of: other) == nil)
        #expect(try firstContent("b") == nil)
        #expect(try firstContent() == .requestClosed)
    }

    // MARK: Text that is not safe yet

    private static let queued = ComputerChatQueuedMessage(id: "m1", text: "later")

    /// The computer answers: the chat has the limits, and `queue` waits.
    private func answer(
        _ link: SilentChatLink, _ model: ComputerChatModel<ChatTranscript>, queue: [ComputerChatQueuedMessage] = [],
        opens: Int = 1
    ) async {
        await eventually("open") { link.opens == opens }
        link.state?.yield(.connected)
        link.policy?.yield(
            ComputerPolicy(
                highestMode: .supervised, supportedGroups: [.chats, .attachments],
                allowedGroups: [.chats, .attachments]))
        link.write(ComputerChatStatus(mode: .supervised, queue: queue))
        await eventually("content") { model.canStop && model.status?.queue == queue }
    }

    private func link(_ chat: String, _ connection: Int) throws -> SilentChatLink {
        try #require(world.connections[connection].links[chat] as? SilentChatLink)
    }

    /// Opens the chat again on its computer, as a tap in the lists does.
    private func comeBack(to chat: String, of computer: String = "c1") async throws -> ComputerChatModel<ChatTranscript> {
        let chats = try #require(computers.select(computer))
        await chats.open()
        let connection = try #require(world.connections.last)
        if connection.links[chat] == nil { connection.links[chat] = SilentChatLink() }
        let model = try #require(chats.makeChat(row(chat), hasConsent: true))
        model.open()
        return model
    }

    @Test(arguments: [nil, RelayFailure.answerLost], ["c1", "c2"])
    func aTapDuringATakeBackKeepsItsText(_ failure: RelayFailure?, _ other: String) async throws {
        var model: ComputerChatModel<ChatTranscript>? = try await write("", in: "a")
        let link = try link("a", 0)
        await answer(link, try #require(model), queue: [Self.queued])
        let gate = Gate()
        link.sendGate = gate
        link.error = failure
        let taking = Task { [model] in await model?.takeBack(Self.queued) }
        await gate.isReached()
        _ = await tap(try target(other, "b"), over: [.computer, .computerChat(row("a"))])
        model = nil
        gate.open()
        await taking.value
        let again = try await comeBack(to: "a")
        if failure != nil {
            #expect(again.draft.isEmpty && again.hasUnsent)
            await eventually("asks") { !link.waits.isEmpty }
            link.takeBackEnd.continuation.yield(nil)
            // The question goes over the connection of the computer now.
            let now = try self.link("a", other == "c1" ? 0 : 2)
            await eventually("the end") { !again.draft.isEmpty }
            #expect(link.waits.last === now.ownRelay)
        }
        #expect(again.draft == "later")
    }

    /// The question about a lost answer takes some seconds, so the person can be back before its end.
    @Test func aTakeBackThatEndsAfterTheReturnKeepsItsText() async throws {
        let model = try await write("", in: "a")
        let old = try link("a", 0)
        await answer(old, model, queue: [Self.queued])
        let gate = Gate()
        old.sendGate = gate
        old.error = .answerLost
        let taking = Task { await model.takeBack(Self.queued) }
        await gate.isReached()
        _ = await tap(try target("c2", "b"), over: [.computer, .computerChat(row("a"))])
        let again = try await comeBack(to: "a")
        let new = try link("a", 2)
        await answer(new, again)
        gate.open()
        await taking.value
        // The snapshot can be older than the command, so the phone loads a new one.
        #expect(new.reloads == 1)
        #expect(again.draft.isEmpty)
        await eventually("asks") { !old.waits.isEmpty }
        old.takeBackEnd.continuation.yield(nil)
        await eventually("the text") { again.draft == "later" }
        #expect(old.waits.count == 1 && old.waits.last === new.ownRelay)
    }

    /// The question of the old connection never ends, so the new one asks again.
    @Test(arguments: [nil, RelayFailure.unreachable])
    func aLostTakeBackIsFollowedOverTheNextConnection(_ end: RelayFailure?) async throws {
        let model = try await write("", in: "a")
        let old = try link("a", 0)
        await answer(old, model, queue: [Self.queued])
        old.error = .answerLost
        await model.takeBack(Self.queued)
        await eventually("asks") { old.waits.count == 1 }
        _ = await tap(try target("c2", "b"), over: [.computer, .computerChat(row("a"))])
        let again = try await comeBack(to: "a")
        #expect(again === model && again.hasUnsent)
        await eventually("asks again") { old.waits.count == 2 }
        #expect(old.waits.last === (try link("a", 2)).ownRelay)
        old.takeBackEnd.continuation.yield(end)
        let text = end == nil ? "later" : ""
        await eventually("the end") { again.draft == text && again.hasUnsent == !text.isEmpty }
    }

    @Test(arguments: [nil, UnlockFailure.cancelled])
    func aTapForAnotherComputerKeepsTheDraft(_ error: UnlockFailure?) async throws {
        var model: ComputerChatModel<ChatTranscript>? = try await write("half a text", in: "a")
        await answer(try link("a", 0), try #require(model))
        let files = FakeFiles()
        files.mediaIDs = ["m1"]
        model?.panels.context.draftFiles = files
        world.key.error = error
        let pages = await tap(try target("c2", "a"), over: [.computer, .computerChat(row("a"))])
        model = nil
        if error == nil {
            #expect(pages == [.computer, .computerChat(ComputerChat(id: "a", title: "", mark: nil))])
            // The same chat id on another computer is another chat.
            #expect(try await comeBack(to: "a", of: "c2").draft.isEmpty)
        } else {
            #expect(pages == [.computer])
            world.key.error = nil
        }
        let again = try await comeBack(to: "a")
        #expect(again.draft == "half a text")
        // The draft goes to the computer over the new connection.
        let new = try link("a", world.connections.count - 1)
        await answer(new, again)
        await again.sendDraft(.send)
        #expect(new.sent == [.send(ComputerChatText("half a text", mediaIDs: ["m1"]))])
        #expect(try link("a", 0).sent.isEmpty)
        #expect(again.draft.isEmpty && files.mediaIDs.isEmpty)
    }

    @Test func aTapForAnUnknownComputerChangesNothing() async throws {
        let model = try await write("half a text", in: "a")
        let current = computers.current
        let pages: [ChatTabPage] = [.computer, .computerChat(row("a"))]
        #expect(await tap(try target("c9", "b"), over: pages) == pages)
        #expect(route.screen == nil)
        #expect(computers.current === current)
        #expect(!model.isClosed && model.draft == "half a text")
        #expect(world.connections.first?.stops == 0)
    }

    enum End: CaseIterable { case remove, pairAgain, signOut, disconnect, removedOnTheComputer }

    @Test(arguments: End.allCases)
    func theDraftsGoWithThePairingAndTheAccount(_ end: End) async throws {
        let model = try await write("half a text", in: "a")
        _ = await tap(try target("c2", "b"), over: [.computer, .computerChat(row("a"))])
        #expect(!model.isClosed)
        switch end {
        case .remove: await computers.remove("c1")
        case .pairAgain: computers.makeAddModel(replacing: "c1").willSave("c1")
        case .signOut: try computers.signOut()
        case .disconnect: computers.disconnect()
        case .removedOnTheComputer:
            await computers.select("c1")?.open()
            try #require(world.connections.last).state.continuation.yield(.stopped(.removed))
        }
        await eventually("the draft is gone") { model.isClosed && model.draft.isEmpty }
    }
}

private final class SilentRelay: ComputerRelay {
    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data { throw RelayFailure.unreachable }
    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}

/// A chat that says only what the test writes.
@MainActor
private final class SilentChatLink: ComputerChatLink {
    typealias Contents = AsyncThrowingStream<ComputerChatContent<ChatTranscript>, any Error>

    let ownRelay = SilentRelay()
    var relay: any ComputerRelay { ownRelay }
    /// How a take-back with a lost answer ended. Nothing is a success.
    private(set) var takeBackEnd = AsyncStream<RelayFailure?>.makeStream()
    /// The connections of the questions about it.
    private(set) var waits: [SilentRelay] = []
    private(set) var state: AsyncStream<RelayState>.Continuation?
    private(set) var policy: AsyncStream<ComputerPolicy>.Continuation?
    private var content: Contents.Continuation?
    private(set) var opens = 0
    private var load = 0
    private(set) var reloads = 0
    private(set) var sent: [ComputerChatAction] = []
    /// Holds the answer of the next command.
    var sendGate: Gate?
    var error: RelayFailure?

    func states() async -> AsyncStream<RelayState> {
        let (stream, continuation) = AsyncStream<RelayState>.makeStream()
        state = continuation
        return stream
    }
    func policies() async -> AsyncStream<ComputerPolicy> {
        let (stream, continuation) = AsyncStream<ComputerPolicy>.makeStream()
        policy = continuation
        return stream
    }
    /// The model opens it last.
    func contents() async -> Contents {
        opens += 1
        load += 1
        let (stream, continuation) = Contents.makeStream()
        content = continuation
        return stream
    }
    func reload() async -> Int {
        reloads += 1
        load += 1
        return load
    }
    func send(_ action: ComputerChatAction) async throws -> Data? {
        sent.append(action)
        _ = try await sendGate?.wait()
        if let error { throw error }
        return nil
    }
    /// The actions of texts by command. The model sends these as commands.
    private var actions: [String: ComputerChatAction] = [:]
    func command(for action: ComputerChatAction) throws -> RemoteCommand {
        let command = try ComputerChatEncoder(chatID: "chat").command(for: action)
        actions[command.id] = action
        return command
    }
    func send(_ command: RemoteCommand) async throws -> Data? { try await send(actions[command.id] ?? .compact) }
    func isDone(_ command: RemoteCommand) async throws -> Bool { false }
    func waitForLostTakeBack(_ action: ComputerChatAction, over relay: any ComputerRelay) async throws {
        if let relay = relay as? SilentRelay { waits.append(relay) }
        // A cancelled question ends its stream.
        takeBackEnd = AsyncStream<RelayFailure?>.makeStream()
        for await end in takeBackEnd.stream {
            if let end { throw end }
            return
        }
        throw CancellationError()
    }
    func start() async {}

    func write(_ status: ComputerChatStatus) {
        content?.yield(ComputerChatContent(load: load, transcript: ChatTranscript(), status: status))
    }
}
