import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// The start, and what becomes of it.
@MainActor
struct ComputerNewChatStartTests {
    private let world = NewChatWorld()
    private var model: ComputerNewChatModel { world.model }
    private var link: FakeNewChatLink { world.link }
    private var key: FakeKey { world.world.key }

    /// Sends, and gives this answer to the start.
    private func send(_ answer: Result<String, any Error>) async {
        let number = link.starts.inputs.count
        let send = Task { await model.send() }
        await link.starts.finish(number, answer)
        await send.value
    }

    /// Sends with a lost answer. The question about it waits.
    private func loseAnswer() async -> Task<Void, Never> {
        let send = Task { await model.send() }
        await link.starts.finish(0, .failure(RelayFailure.answerLost))
        await eventually("the phone asks") { link.results.inputs.count == 1 }
        return send
    }

    @Test func startsOneChatWithTheChoices() async {
        await world.ready()
        model.choose(repository: "r1")
        model.choose(branch: "next")
        model.choose(account: "a2")
        model.choose(effort: "high")
        model.set(fast: true)
        model.set(planning: true)
        let settings = model.settings
        await send(.success("chat1"))
        let request = link.starts.inputs[0]
        #expect(
            request
                == ComputerNewChatRequest(
                    clientTurnID: request.clientTurnID, text: "Fix it", target: .repository("r1", branch: "next"),
                    model: "codex/big", accountID: "a2", effort: "high", isFast: true, isPlanning: true,
                    mode: .supervised, language: "he", timeZone: "Asia/Jerusalem"))
        #expect(UUID(uuidString: request.clientTurnID) != nil)
        #expect(model.started == .init(computerID: "c1", chatID: "chat1") && model.text.isEmpty)
        #expect(world.memory.saved == ["c1/repository:r1": settings])

        model.text = "Again"
        await model.send()
        #expect(link.starts.inputs.count == 1)
    }

    @Test func aDoubleTapStartsOneChat() async {
        await world.ready()
        let first = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        await model.send()
        model.choose(folder: "f2")
        model.choose(model: "credit/one")
        await model.select(.cloud)
        #expect(model.target == .folder("f1") && model.settings?.model == "codex/big")
        #expect(model.place == .computer("c1"))
        await link.starts.finish(0, .success("chat1"))
        await first.value
        #expect(link.starts.inputs.count == 1)
    }

    @Test func needsATextAndConsent() async {
        await world.ready()
        model.text = " \n"
        #expect(model.obstacle == .noText && !model.canSend)
        model.text = "Hi"
        model.hasConsent = false
        #expect(model.obstacle == .noConsent && !model.canSend)
        model.choose(model: "credit/one")
        #expect(model.settings?.model == "credit/one")
        await model.send()
        #expect(link.starts.inputs.isEmpty)
        model.hasConsent = true
        #expect(model.canSend)
    }

    // MARK: Face ID

    @Test func aSupervisedStartUsesTheOpenKey() async {
        await world.ready()
        #expect(key.questions == 1)
        await send(.success("chat1"))
        #expect(key.questions == 1)
    }

    @Test(arguments: [ComputerChatMode.autoAcceptEdits, .auto])
    func aWiderModeAsksEachTime(_ mode: ComputerChatMode) async {
        await world.ready()
        model.choose(mode: mode)
        await send(.success("chat1"))
        #expect(key.questions == 2 && link.starts.inputs[0].mode == mode)
    }

    @Test func withoutFaceIDNothingGoesOut() async {
        await world.ready()
        model.choose(mode: .auto)
        key.error = .cancelled
        await model.send()
        #expect(model.problem == .notConfirmed && model.sending == .no)
        key.error = .noPasscode
        await model.send()
        #expect(model.problem == .noPasscode)
        #expect(link.starts.inputs.isEmpty && model.text == " Fix it ")
    }

    /// Runs something during the question for Face ID. Nothing may go out after it.
    private func change(_ change: () async -> Void) async {
        await world.ready()
        model.choose(mode: .auto)
        let gate = Gate()
        key.gates["c1"] = gate
        let send = Task { await model.send() }
        await gate.isReached()
        // A wrong start must fail the test and not wait for an answer.
        link.starts.answer = { _ in "wrong" }
        await change()
        gate.open()
        await send.value
        #expect(link.starts.inputs.isEmpty)
    }

    @Test func aLowerLimitDuringFaceID() async {
        await change { await world.update { $0.highestMode = .supervised } }
        #expect(model.problem == .changed && model.sending == .no && model.settings?.mode == .supervised)
    }

    @Test func anotherPayerDuringFaceID() async {
        await change {
            await world.update {
                $0.accounts = []
                $0.models[0] = .init(id: "codex/big", name: "Big", payer: .credit)
            }
        }
        #expect(model.problem == .changed)
    }

    @Test func offlineDuringFaceID() async {
        await change {
            link.emit(.waiting(.offline))
            await eventually("the computer is offline") { model.connection == .waiting(.offline) }
        }
        #expect(model.problem == .changed && model.failure == .offline)
    }

    @Test func consentTakenBackDuringFaceID() async {
        await change { model.hasConsent = false }
        #expect(model.problem == .changed)
    }

    @Test func closeDuringFaceID() async {
        await change { model.close() }
        #expect(model.problem == nil && model.sending == .no && model.text.isEmpty)
    }

    // MARK: Refusals

    @Test func aRefusalSaysWhyAndReadsTheChoicesAgain() async {
        await world.ready()
        let send = Task { await model.send() }
        await link.starts.finish(0, .failure(RelayFailure.refused(code: "cli_signed_out")))
        var report = ComputerNewChatReport.full
        report.clis[0].isSignedIn = .no
        await link.reports.finish(1, .success(report))
        await send.value
        #expect(model.problem == .signedOut && model.sending == .no)
        #expect(model.obstacle == .missing(.model) && model.gone == [.model])
        #expect(model.text == " Fix it " && link.results.inputs.isEmpty)
        #expect(world.memory.saved.isEmpty)
    }

    /// The computer sends the general code, and the words for this case as the reason.
    @Test func theReasonOfARefusalCounts() async {
        await world.ready()
        let send = Task { await model.send() }
        await link.starts.finish(0, .failure(RelayFailure.refused(code: "failed", reason: "cli_signed_out")))
        await link.reports.finish(1, .success(.full))
        await send.value
        #expect(model.problem == .signedOut && model.text == " Fix it ")
    }

    @Test func aStartWithNoWayThroughTheServerSaysSo() async {
        await world.ready()
        let send = Task { await model.send() }
        let failure = RelayFailure.refused(code: RoutedRelay.serverNeededCode, reason: RoutedRelay.consentReason)
        await link.starts.finish(0, .failure(failure))
        await link.reports.finish(1, .success(.full))
        await send.value
        #expect(model.problem == .failed(failure) && model.text == " Fix it ")
    }

    @Test func aLostStartThatFailedSaysWhyAndKeepsTheText() async {
        await world.ready()
        let send = await loseAnswer()
        await link.results.finish(0, .success(.refused(code: "start_failed")))
        await link.reports.finish(1, .success(.full))
        await send.value
        #expect(model.problem == .notStarted && model.canSend && model.text == " Fix it ")
    }

    @Test func aSendAfterARefusalHasANewID() async {
        await world.ready()
        for number in 0...1 {
            let send = Task { await model.send() }
            await link.starts.finish(number, .failure(RelayFailure.refused(code: "folder_not_allowed")))
            await link.reports.finish(number + 1, .success(.full))
            await send.value
        }
        #expect(Set(link.starts.inputs.map(\.clientTurnID)).count == 2)
    }

    @Test func consentIsOffOnTheServer() async {
        await world.ready()
        await send(.failure(RelayFailure.noConsent))
        #expect(!model.hasConsent && model.obstacle == .noConsent && model.sending == .no)
    }

    @Test func aStartThatDidNotLeaveThePhoneCanGoAgain() async {
        await world.ready()
        await send(.failure(RelayFailure.unreachable))
        #expect(model.problem == .failed(.unreachable) && model.canSend)
        await send(.success("chat1"))
        #expect(model.problem == nil && model.started?.chatID == "chat1")
        #expect(Set(link.starts.inputs.map(\.clientTurnID)).count == 1)
    }

    // MARK: Lost answer

    @Test func aLostAnswerAsksAndFindsTheChat() async {
        await world.ready()
        let settings = model.settings
        let send = await loseAnswer()
        #expect(model.sending == .asking && !model.canSend)
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await send.value
        #expect(link.results.inputs == [link.starts.inputs[0].clientTurnID])
        #expect(link.starts.inputs.count == 1 && model.started?.chatID == "chat1")
        #expect(world.memory.saved == ["c1/folder:f1": settings])
    }

    @Test func anErrorThatThePhoneDoesNotKnowIsALostAnswer() async {
        await world.ready()
        link.results.answer = { _ in .started(chatID: "chat1") }
        await send(.failure(CancellationError()))
        #expect(model.started?.chatID == "chat1")
    }

    @Test func aStartThatDidNotArriveGoesAgainWithTheSameID() async {
        await world.ready()
        let first = await loseAnswer()
        await link.results.finish(0, .success(.notStarted))
        await first.value
        #expect(model.problem == .notStarted && model.canSend)
        await send(.success("chat1"))
        #expect(link.starts.inputs[0] == link.starts.inputs[1])
    }

    @Test func anUnknownResultClosesEverythingUntilTheComputerAnswers() async {
        await world.ready()
        let send = await loseAnswer()
        await link.results.finish(0, .success(.unknown))
        await send.value
        #expect(model.sending == .unknown && !model.canSend && !model.canChange)
        await model.send()
        await model.select(.cloud)
        model.choose(folder: "f2")
        #expect(link.starts.inputs.count == 1 && model.place == .computer("c1") && model.target == .folder("f1"))

        let again = Task { await model.askAgain() }
        await eventually("the phone asks again") { link.results.inputs.count == 2 }
        await model.askAgain()
        #expect(link.results.inputs.count == 2)
        await link.results.finish(1, .success(.started(chatID: "chat1")))
        await again.value
        #expect(model.started?.chatID == "chat1" && link.starts.inputs.count == 1)
    }

    @Test func aNewConnectionAsksByItself() async {
        await world.ready()
        let send = await loseAnswer()
        link.emit(.waiting(.offline))
        await link.results.finish(0, .failure(RelayFailure.offline))
        await send.value
        #expect(model.sending == .unknown)
        link.emit(.connected)
        await link.results.finish(1, .success(.started(chatID: "chat1")))
        await eventually("the chat is known") { model.started?.chatID == "chat1" }
        #expect(link.starts.inputs.count == 1)
    }

    /// Loses the answer, and ends the connection while the phone does not know the result.
    private func loseConnection(isLocked: Bool = false) async {
        await world.ready()
        let send = await loseAnswer()
        await link.results.finish(0, .success(.unknown))
        await send.value
        if isLocked { world.world.services.unlock.lock() }
        link.stream.continuation.finish()
        await eventually("the connection is gone") { model.report == nil }
    }

    @Test func aNewConnectionAfterAStopStillAsksForTheLostStart() async {
        await loseConnection()
        await model.retry()
        #expect(world.links.count == 2)
        link.emit(.connected)
        await link.reports.finish(0, .success(.full))
        await eventually("the report is here") { model.report != nil }
        await eventually("the phone asks for the lost start") { link.results.inputs.count == 1 }
        #expect(link.results.inputs == [world.links[0].starts.inputs[0].clientTurnID])
        #expect(!model.canSend)
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await eventually("the chat is known") { model.started?.chatID == "chat1" }
        #expect(link.starts.inputs.isEmpty)
        #expect(world.memory.saved.keys.sorted() == ["c1/folder:f1"])
    }

    @Test func aChangedRequestWaitsForTheResultOfTheLostStart() async {
        await loseConnection()
        #expect(model.obstacle == .startUnknown && model.canChange)
        model.text = "Another text"
        await model.retry()
        link.emit(.connected)
        await link.reports.finish(0, .success(.full))
        await eventually("the report is here") { model.report != nil }
        await eventually("the phone asks") { link.results.inputs.count == 1 }
        model.choose(folder: "f2")
        await model.send()
        #expect(link.starts.inputs.isEmpty && model.target == nil && !model.canChange)
        await link.results.finish(0, .success(.notStarted))
        await eventually("the start is open again") { model.problem == .notStarted }
        model.choose(folder: "f2")
        await send(.success("chat2"))
        #expect(link.starts.inputs[0].text == "Another text")
        #expect(link.starts.inputs[0].clientTurnID == world.links[0].starts.inputs[0].clientTurnID)
        #expect(model.started?.chatID == "chat2")
    }

    @Test func aNewerTextStaysWhenTheLostStartHasAChat() async {
        await loseConnection()
        model.text = "Another text"
        await model.retry()
        link.results.answer = { _ in .started(chatID: "chat1") }
        link.emit(.connected)
        await link.reports.finish(0, .success(.full))
        await eventually("the report is here") { model.report != nil }
        await eventually("the phone says so") { model.problem == .startedBefore }
        #expect(model.started == nil && model.text == "Another text")
        model.choose(folder: "f1")
        await send(.success("chat2"))
        #expect(link.starts.inputs[0].clientTurnID != world.links[0].starts.inputs[0].clientTurnID)
        #expect(model.started?.chatID == "chat2")
    }

    @Test func aLostStartStaysWithItsComputer() async {
        await loseConnection()
        await world.open(on: "c4")
        model.choose(folder: "f1")
        #expect(model.canSend && link.results.inputs.isEmpty)
        await model.select(.computer("c1"))
        link.emit(.connected)
        await link.reports.finish(0, .success(.full))
        await eventually("the report is here") { model.report != nil }
        await link.results.finish(0, .success(.unknown))
        await eventually("the result is unknown") { model.sending == .unknown }
        model.choose(folder: "f1")
        await model.send()
        #expect(link.starts.inputs.isEmpty)
    }

    @Test func aNewConnectionDuringTheOldQuestionAsksAgain() async {
        await world.ready()
        let send = await loseAnswer()
        let old = link
        old.emit(.stopped(.updateNeeded(.computer)))
        await eventually("the connection stops") { model.connection == .stopped(.updateNeeded(.computer)) }
        await model.retry()
        link.emit(.connected)
        await eventually("the new connection is open") { model.connection == .connected }
        await old.results.finish(0, .failure(RelayFailure.answerLost))
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await send.value
        #expect(model.started?.chatID == "chat1" && link.starts.inputs.isEmpty)
    }

    // MARK: The end of a pairing

    private static let last = ComputerNewChatSettings(model: "codex/big")

    private func remember() {
        world.memory.saved = ["c1/folder:f1": Self.last, "c4/folder:f1": Self.last]
    }

    @Test func aRemovalInTheListDeletesTheLastChoices() async {
        remember()
        await model.computers.remove("c1")
        #expect(world.memory.saved.keys.sorted() == ["c4/folder:f1"])
    }

    @Test func aRemovalInTheChatsDeletesTheLastChoices() async throws {
        remember()
        let chats = try #require(model.computers.select("c1"))
        await chats.open()
        world.world.connections.last?.state.continuation.yield(.stopped(.removed))
        await eventually("the choices are gone") { world.memory.saved.keys.sorted() == ["c4/folder:f1"] }
    }

    @Test(arguments: ["c1", "c9"])
    func aNewPairingDeletesTheLastChoicesOfTheOldOne(newID: String) async {
        remember()
        let add = model.computers.makeAddModel(replacing: "c1")
        add.typeCode()
        let pairing = Task { await add.submit("code") }
        world.world.pairing.allow(SavedComputer(id: newID, name: "Studio", keys: Data([9])))
        await pairing.value
        #expect(world.memory.saved.keys.sorted() == ["c4/folder:f1"])
    }

    @Test func aSignOutDeletesTheLastChoices() throws {
        remember()
        try model.computers.signOut()
        #expect(world.memory.saved.isEmpty)
    }

    /// The pairing ends in another place while the start is on its way.
    @Test(arguments: [true, false])
    func aStartOfAnEndedPairingLeavesNothing(isPairedAgain: Bool) async throws {
        await world.ready()
        let send = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        let services = model.computers.services
        try services.store.delete("c1")
        let new = SavedComputer(id: "c1", name: "Studio", keys: Data([9]))
        if isPairedAgain { try services.store.save(new) }
        await link.starts.finish(0, .success("chat1"))
        await send.value
        #expect(world.memory.saved.isEmpty && model.started == nil && model.problem == .startUnknown)
        link.emit(.stopped(.removed))
        await eventually("the phone forgets the folders") { model.report == nil }
        #expect(world.world.store.saved.contains(new) == isPairedAgain)
    }

    // MARK: Offline and removed

    @Test func theComputerGoesOfflineWhileTheSheetIsOpen() async {
        await world.ready()
        link.emit(.waiting(.offline))
        await eventually("the start is closed") { model.obstacle == .notConnected }
        #expect(model.failure == .offline && !model.canSend)
        #expect(model.settings?.model == "codex/big" && model.text == " Fix it ")
        await model.retry()
        #expect(link.retries == 1)
        link.emit(.connected)
        await link.reports.finish(1, .success(.full))
        await eventually("the start is open again") { model.canSend }
    }

    @Test func theComputerRemovesThePhone() async {
        await world.ready()
        world.memory.saved = ["c1/folder:f1": .init(), "c4/folder:f1": .init()]
        link.emit(.stopped(.removed))
        await eventually("the phone forgets the computer") { model.report == nil }
        #expect(model.failure == .removed && !model.canSend && model.target == nil && model.settings == nil)
        #expect(world.memory.saved.keys.sorted() == ["c4/folder:f1"])
        #expect(!world.world.store.saved.contains { $0.id == "c1" })
        #expect(model.text == " Fix it ")
        await eventually("the list leaves it out") { model.rows.map(\.id) == ["c2", "c4"] }
        await model.select(.cloud)
        #expect(model.failure == nil)
    }

    @Test func aReportAfterTheRemovalDoesNotCount() async {
        await world.open()
        let load = Task { await model.load() }
        await eventually("the read starts") { link.reports.inputs.count == 2 }
        link.emit(.stopped(.removed))
        await eventually("the phone forgets the computer") { model.report == nil }
        await link.reports.finish(1, .success(.full))
        await load.value
        #expect(model.report == nil && model.failure == .removed)
    }

    @Test(arguments: [true, false])
    func aRemovalDuringTheStart(answersAfterIt: Bool) async {
        await world.ready()
        let send = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        link.emit(.stopped(.removed))
        await eventually("the phone forgets the computer") { model.report == nil }
        link.results.answer = { _ in throw RelayFailure.removed }
        await link.starts.finish(0, answersAfterIt ? .success("chat1") : .failure(RelayFailure.answerLost))
        await send.value
        #expect(model.sending == .no && model.started == nil && !model.canSend)
        #expect(answersAfterIt ? model.problem == .startUnknown : model.obstacle == .startUnknown)
        #expect(world.memory.saved.isEmpty && model.canChange)
    }

    @Test func aRemovalAfterALostAnswer() async {
        await world.ready()
        let send = await loseAnswer()
        await link.results.finish(0, .success(.unknown))
        await send.value
        link.emit(.stopped(.removed))
        await eventually("the phone stops to ask") { model.obstacle == .startUnknown }
        #expect(model.sending == .no && link.starts.inputs.count == 1)
    }

    @Test func theAppClosesTheComputer() async {
        await world.ready()
        link.stream.continuation.finish()
        await eventually("the content goes away") { model.report == nil }
        #expect(!model.canSend && model.failure == .unreachable)
        await model.retry()
        #expect(world.links.count == 2 && model.connection == .connecting)
    }

    @Test func anotherTryAfterTheKeyLockedAsksForFaceID() async {
        await world.ready()
        link.emit(.stopped(.unreachable))
        await eventually("the connection stops") { model.connection == .stopped(.unreachable) }
        world.world.services.unlock.lock()
        key.error = .cancelled
        await model.retry()
        #expect(key.questions == 2 && world.links.count == 1)
        #expect(model.access == .locked && model.obstacle == .locked && model.text == " Fix it ")
        key.error = nil
        await model.openComputer()
        #expect(model.access == .open && world.links.count == 2 && model.connection == .connecting)
    }

    @Test func anotherTryWithTheOpenKeyDoesNotAsk() async {
        await world.ready()
        link.emit(.stopped(.unreachable))
        await eventually("the connection stops") { model.connection == .stopped(.unreachable) }
        await model.retry()
        #expect(key.questions == 1 && world.links.count == 2)
    }

    /// The app closes each computer when the phone locks.
    @Test func aLockedPhoneShowsTheLock() async {
        await loseConnection(isLocked: true)
        #expect(model.access == .locked && model.obstacle == .locked)
        await model.openComputer()
        #expect(key.questions == 2 && world.links.count == 2)
        link.emit(.connected)
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await eventually("the chat is known") { model.started?.chatID == "chat1" }
    }

    // MARK: Close

    @Test(arguments: [true, false])
    func closeDuringTheStart(works: Bool) async {
        await world.ready()
        let send = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        model.close()
        await link.starts.finish(0, works ? .success("chat1") : .failure(RelayFailure.answerLost))
        await send.value
        #expect(model.started == nil && model.problem == nil && world.memory.saved.isEmpty)
        #expect(link.results.inputs.isEmpty && model.report == nil && model.text.isEmpty)
        await model.select(.computer("c4"))
        await model.retry()
        #expect(world.links.count == 1)
    }

    @Test func closeDuringTheQuestionAboutALostAnswer() async {
        await world.ready()
        let send = await loseAnswer()
        model.close()
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await send.value
        #expect(model.started == nil && model.sending == .no && world.memory.saved.isEmpty)
    }

    @Test func closeDuringALoad() async {
        await world.open()
        let load = Task { await model.load() }
        await eventually("the read starts") { link.reports.inputs.count == 2 }
        model.close()
        await link.reports.finish(1, .success(.full))
        await load.value
        #expect(model.report == nil && model.loadFailure == nil)
    }

    // MARK: A new sheet after a start with no result

    /// Closes the sheet during the start, and opens a new one. It asks for the first start.
    private func reopenDuringTheStart(text: String = " Fix it ") async -> Task<Void, Never> {
        await world.ready()
        let send = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        await world.reopen(text: text)
        await eventually("the new sheet asks") { link.results.inputs.count == 1 }
        #expect(link.results.inputs == [world.links[0].starts.inputs[0].clientTurnID])
        return send
    }

    @Test func aNewSheetOpensTheChatOfTheStartOnItsWay() async {
        let first = await reopenDuringTheStart()
        #expect(!model.canSend)
        await model.send()
        #expect(link.starts.inputs.isEmpty)
        await world.links[0].starts.finish(0, .success("chat1"))
        await first.value
        #expect(!model.canSend)
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await eventually("the chat is known") { model.started?.chatID == "chat1" }
        #expect(link.starts.inputs.isEmpty)
    }

    @Test func aNewSheetAsksAfterALostAnswer() async {
        await world.ready()
        let first = await loseAnswer()
        await world.reopen()
        await world.links[0].results.finish(0, .success(.unknown))
        await first.value
        #expect(!model.canSend)
        await link.results.finish(0, .success(.notStarted))
        await eventually("the start is open again") { model.problem == .notStarted }
        model.choose(folder: "f1")
        await send(.success("chat1"))
        #expect(link.starts.inputs.map(\.clientTurnID) == [world.links[0].starts.inputs[0].clientTurnID])
    }

    @Test func aNewSheetKeepsAnotherText() async {
        let first = await reopenDuringTheStart(text: "Another text")
        await link.results.finish(0, .success(.started(chatID: "chat1")))
        await eventually("the phone says so") { model.problem == .startedBefore }
        #expect(model.started == nil && model.text == "Another text")
        await world.links[0].starts.finish(0, .success("chat1"))
        await first.value
    }

    /// The first start did not leave the phone, so there is nothing to ask for.
    @Test func aSureNoAfterTheCloseFreesTheNextSheet() async {
        let first = await reopenDuringTheStart()
        await world.links[0].starts.finish(0, .failure(RelayFailure.offline))
        await first.value
        await link.results.finish(0, .failure(RelayFailure.offline))
        await eventually("the question ends") { model.canChange }
        model.choose(folder: "f1")
        #expect(model.canSend)
    }

    /// The computer stopped during the start, so it never knows. The person reads that before a send.
    @Test(arguments: [true, false])
    func aNewSheetLetsThePersonDecide(isSameText: Bool) async {
        let first = await reopenDuringTheStart(text: isSameText ? " Fix it " : "Another text")
        await link.results.finish(0, .success(.unknown))
        await eventually("the phone says so") { model.problem == .startUnknown }
        model.choose(folder: "f1")
        await send(.success("chat2"))
        // With the same id the computer makes no second chat.
        let isSameID = link.starts.inputs[0].clientTurnID == world.links[0].starts.inputs[0].clientTurnID
        #expect(isSameID == isSameText && model.started?.chatID == "chat2")
        await world.links[0].starts.finish(0, .failure(RelayFailure.answerLost))
        await first.value
        // The chat of another text says nothing about the first start.
        #expect(unfinishedIDs == (isSameText ? [] : [firstID]))
    }

    // MARK: Other choices after a start with no result

    private var firstID: String { world.links[0].starts.inputs[0].clientTurnID }
    private var unfinishedIDs: [String] {
        (model.computers.unfinishedStarts["c1"] ?? []).map(\.request.clientTurnID)
    }

    /// A new sheet, in which the person selects another folder and a wider mode for the same text, and sends.
    /// The phone asks for the first start before it sends anything.
    private func sendOtherChoices() async -> Task<Void, Never> {
        let first = await reopenDuringTheStart()
        await link.results.finish(0, .success(.unknown))
        await eventually("the phone says so") { model.problem == .startUnknown }
        await world.links[0].starts.finish(0, .failure(RelayFailure.answerLost))
        await first.value
        model.choose(folder: "f2")
        model.choose(mode: .auto)
        let send = Task { await model.send() }
        await eventually("the phone asks first") { link.results.inputs.count == 2 || !link.starts.inputs.isEmpty }
        #expect(link.starts.inputs.isEmpty && link.results.inputs == [firstID, firstID])
        return send
    }

    private func expectOtherChoicesStay() {
        #expect(model.started == nil && model.text == " Fix it ")
        #expect(model.target == .folder("f2") && model.settings?.mode == .auto)
        #expect(world.memory.saved["c1/folder:f2"] == nil)
    }

    @Test func theEarlierChatIsNoSuccessOfOtherChoices() async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .success(.started(chatID: "chat1")))
        await send.value
        #expect(link.starts.inputs.isEmpty)
        #expect(model.problem == .startedEarlier(chatID: "chat1", text: "Fix it"))
        expectOtherChoicesStay()
        #expect(world.memory.saved["c1/folder:f1"]?.mode == .supervised)

        // The next send is on purpose, so it starts a second chat.
        await self.send(.success("chat2"))
        #expect(link.starts.inputs.count == 1 && link.starts.inputs[0].clientTurnID != firstID)
        #expect(link.starts.inputs[0].target == .folder("f2") && link.starts.inputs[0].mode == .auto)
        #expect(model.started?.chatID == "chat2" && world.memory.saved["c1/folder:f2"]?.mode == .auto)
    }

    @Test(arguments: [true, false])
    func theEarlierChatOpens(isSameText: Bool) async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .success(.started(chatID: "chat1")))
        await send.value
        if !isSameText { model.text = "Newer text" }
        model.openEarlierChat()
        #expect(model.started == .init(computerID: "c1", chatID: "chat1"))
        #expect(model.text == (isSameText ? "" : "Newer text"))
        #expect(link.starts.inputs.isEmpty)
    }

    /// The computer removes this phone while the sheet offers the earlier chat.
    @Test(arguments: [true, false])
    func aRemovalTakesTheEarlierChatAway(isUnsure: Bool) async {
        let send = await sendOtherChoices()
        if isUnsure {
            await link.results.finish(1, .success(.unknown))
            await link.starts.finish(0, .success("chat1"))
        } else {
            await link.results.finish(1, .success(.started(chatID: "chat1")))
        }
        await send.value
        #expect(model.problem?.earlierChat?.id == "chat1")
        link.emit(.stopped(.removed))
        await eventually("the choices are gone") { model.report == nil }
        #expect(model.problem == nil)
        model.openEarlierChat()
        #expect(model.started == nil && model.text == " Fix it ")
    }

    /// The pairing can go before the connection tells the sheet about it.
    @Test func theEarlierChatDoesNotOpenWithNoPairing() async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .success(.started(chatID: "chat1")))
        await send.value
        world.world.store.saved = []
        model.openEarlierChat()
        #expect(model.started == nil && model.text == " Fix it ")
    }

    /// Nobody knows about the first text. The second text surely has no chat, and that says nothing about the first.
    @Test(arguments: [ComputerNewChatResult.notStarted, .refused(code: "start_failed")])
    func aSureNoToAnotherTextKeepsTheFirstStart(result: ComputerNewChatResult) async {
        let send = await sendAnotherText()
        await link.results.finish(1, .success(result))
        if result != .notStarted { await link.reports.finish(1, .success(.full)) }
        await send.value
        await expectTheFirstIDAgain()
    }

    /// The same, when the sheet closed before the answer about the second text.
    @Test func aSureNoInALaterSheetKeepsTheFirstStart() async {
        let send = await sendAnotherText()
        let second = link
        await world.reopen(text: "Another text")
        await second.results.finish(1, .failure(RelayFailure.offline))
        await send.value
        await link.results.finish(0, .success(.notStarted))
        await eventually("the phone says so") { model.problem == .notStarted }
        model.choose(folder: "f1")
        await expectTheFirstIDAgain()
    }

    /// Nobody knows about both texts. The first one still has its own id.
    @Test func theFirstTextKeepsItsIDBehindANewerUnknownStart() async {
        let send = await sendAnotherText()
        let second = link
        await world.reopen(text: "Another text")
        await second.results.finish(1, .failure(RelayFailure.offline))
        await send.value
        await link.results.finish(0, .success(.unknown))
        await eventually("the phone says so") { model.problem == .startUnknown }
        model.choose(folder: "f1")
        let secondID = second.starts.inputs[0].clientTurnID
        await expectTheFirstIDAgain(stays: [secondID])

        // The next sheet asks for the second start.
        await world.reopen(text: "Another text")
        await link.results.finish(0, .success(.started(chatID: "chat2")))
        await eventually("the second chat is known") { model.started?.chatID == "chat2" }
        #expect(link.results.inputs == [secondID] && unfinishedIDs.isEmpty)
    }

    /// The second text gets its chat, and that says nothing about the first one.
    @Test(arguments: [true, false])
    func aChatOfAnotherTextKeepsTheFirstStart(isFoundLater: Bool) async {
        if isFoundLater {
            let send = await sendAnotherText()
            await link.results.finish(1, .success(.started(chatID: "chat2")))
            await send.value
        } else {
            let first = await reopenDuringTheStart(text: "Another text")
            await link.results.finish(0, .success(.unknown))
            await eventually("the phone says so") { model.problem == .startUnknown }
            await world.links[0].starts.finish(0, .failure(RelayFailure.answerLost))
            await first.value
            model.choose(folder: "f1")
            await send(.success("chat2"))
        }
        #expect(model.started?.chatID == "chat2" && unfinishedIDs == [firstID])

        await world.reopen()
        await link.results.finish(0, .success(.unknown))
        await eventually("the phone says so") { model.problem == .startUnknown }
        model.choose(folder: "f1")
        await expectTheFirstIDAgain()
    }

    /// The computer never knows any of many starts. Each new sheet still lets the person send.
    @Test func manyUnknownStartsBlockNoSheet() async {
        await world.ready()
        for number in 0..<25 {
            let text = "Text \(number)"
            model.text = text
            #expect(model.canSend)
            guard model.canSend else { return }
            let old = link
            let question = old.results.inputs.count
            let send = Task { await model.send() }
            await old.starts.finish(0, .failure(RelayFailure.answerLost))
            await eventually("the phone asks") { old.results.inputs.count == question + 1 }
            await world.reopen(text: text)
            await old.results.finish(question, .failure(RelayFailure.offline))
            await send.value
            await link.results.finish(0, .success(.unknown))
            await eventually("the phone says so") { model.problem == .startUnknown && model.canChange }
            model.choose(folder: "f1")
        }
        #expect(unfinishedIDs.count == 20 && Set(unfinishedIDs).count == 20)
        #expect(unfinishedIDs.last == link.results.inputs[0])
        model.text = "The last text"
        await send(.success("chat1"))
        // The oldest one made room for the last text, and that one has its chat.
        #expect(model.started?.chatID == "chat1" && unfinishedIDs.count == 19)
    }

    /// A new sheet in which the person sends another text after an unknown start. Its answer is lost too.
    private func sendAnotherText() async -> Task<Void, Never> {
        let first = await reopenDuringTheStart(text: "Another text")
        await link.results.finish(0, .success(.unknown))
        await eventually("the phone says so") { model.problem == .startUnknown }
        await world.links[0].starts.finish(0, .failure(RelayFailure.answerLost))
        await first.value
        model.choose(folder: "f1")
        let send = Task { await model.send() }
        await link.starts.finish(0, .failure(RelayFailure.answerLost))
        await eventually("the phone asks for the second start") { link.results.inputs.count == 2 }
        #expect(link.starts.inputs[0].clientTurnID != firstID)
        return send
    }

    /// The person writes the first text again. With its id the computer makes no second chat.
    private func expectTheFirstIDAgain(stays: [String] = []) async {
        model.text = "Fix it"
        #expect(model.canSend)
        guard model.canSend else { return }
        await send(.success("chat1"))
        #expect(link.starts.inputs.last?.clientTurnID == firstID)
        #expect(model.started?.chatID == "chat1" && unfinishedIDs == stays)
    }

    @Test(arguments: [ComputerNewChatResult.notStarted, .refused(code: "start_failed")])
    func otherChoicesStartWhenThereIsNoEarlierChat(result: ComputerNewChatResult) async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .success(result))
        await link.starts.finish(0, .success("chat2"))
        await send.value
        #expect(link.starts.inputs[0].target == .folder("f2") && link.starts.inputs[0].mode == .auto)
        // A refused id starts no chat any more.
        #expect((link.starts.inputs[0].clientTurnID == firstID) == (result == .notStarted))
        #expect(model.started?.chatID == "chat2" && model.problem == nil && model.text.isEmpty)
        #expect(world.memory.saved["c1/folder:f2"]?.mode == .auto)
    }

    /// The same id cannot make a second chat, but its chat can have the choices of the first start.
    @Test(arguments: [true, false])
    func anUnknownEarlierStartIsNoSuccessOfOtherChoices(arrives: Bool) async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .success(.unknown))
        await link.starts.finish(0, arrives ? .success("chat1") : .failure(RelayFailure.answerLost))
        if !arrives { await link.results.finish(2, .success(.started(chatID: "chat1"))) }
        await send.value
        #expect(link.starts.inputs.map(\.clientTurnID) == [firstID])
        #expect(model.problem == .startedUnsure(chatID: "chat1", text: "Fix it"))
        expectOtherChoicesStay()
        #expect(world.memory.saved.isEmpty)
        let second = Task { await model.send() }
        await link.starts.finish(1, .success("chat2"))
        await second.value
        #expect(link.starts.inputs[1].clientTurnID != firstID && model.started?.chatID == "chat2")
    }

    @Test func withNoAnswerAboutTheEarlierStartOtherChoicesDoNotGo() async {
        let send = await sendOtherChoices()
        await link.results.finish(1, .failure(RelayFailure.offline))
        await send.value
        #expect(link.starts.inputs.isEmpty && model.problem == .startUnknown && model.sending == .no)
        expectOtherChoicesStay()
        #expect(model.computers.unfinishedStarts["c1"]?.last?.request.clientTurnID == firstID)
    }

    @Test func aLowerLimitDuringTheQuestionAboutTheEarlierStart() async {
        let send = await sendOtherChoices()
        await world.update { $0.highestMode = .supervised }
        await link.results.finish(1, .success(.notStarted))
        await send.value
        #expect(link.starts.inputs.isEmpty && model.problem == .changed && model.sending == .no)
    }

    /// The connection stopped, the person changed the choices, and the next connection finds the earlier chat.
    @Test func aNewConnectionFindsTheChatOfTheEarlierChoices() async {
        await world.ready()
        let send = await loseAnswer()
        link.emit(.stopped(.unreachable))
        await link.results.finish(0, .success(.unknown))
        await send.value
        await eventually("the choices are open") { model.canChange }
        model.choose(folder: "f2")
        model.choose(mode: .auto)
        await model.retry()
        link.results.answer = { _ in .started(chatID: "chat1") }
        link.emit(.connected)
        await eventually("the phone says so") { model.problem != nil || model.started != nil }
        #expect(model.problem == .startedEarlier(chatID: "chat1", text: "Fix it"))
        expectOtherChoicesStay()
        await link.reports.finish(0, .success(.full))
    }

    @Test func aSignOutForgetsTheStart() async throws {
        await world.ready()
        let first = Task { await model.send() }
        await eventually("the start is on its way") { link.starts.inputs.count == 1 }
        #expect(model.computers.unfinishedStarts.count == 1)
        model.close()
        try model.computers.signOut()
        await link.starts.finish(0, .failure(RelayFailure.answerLost))
        await first.value
        #expect(model.computers.unfinishedStarts.isEmpty)
    }

    /// The sheet can open another computer. The page below it still shows the first one.
    @Test func theCloseBringsBackTheComputerOfThePage() async {
        let computers = model.computers
        computers.select("c1")
        await model.start(on: "c1")
        computers.select("c4")
        model.close()
        #expect(computers.current?.computer.id == "c1")
    }
}
