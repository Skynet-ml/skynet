import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct ComputerChatModelTests {
    let world = World()
    let link = FakeChatLink()

    static let approval = ComputerChatApproval(
        id: "a1", turnID: "t1", kind: .command, tool: "bash", command: "rm -rf build", folder: "web")
    static let question = ComputerChatQuestion(
        id: "q1", turnID: "t1",
        items: [.init(id: "1", text: "Which?", options: [.init(label: "A"), .init(label: "B")])])
    static let queued = ComputerChatQueuedMessage(id: "m1", text: "later")

    /// Opens a chat that runs a turn with an approval, a question and a queued message.
    private func open(
        mode: ComputerChatMode = .supervised, limit: ComputerChatMode = .supervised, consent: Bool = true,
        _ change: (inout ComputerChatStatus) -> Void = { _ in }
    ) async -> ComputerChatModel<[String]> {
        let model = ComputerChatModel(
            computer: World.studio, chatID: "chat", title: "Fix", link: link, unlock: world.unlock, hasConsent: consent)
        model.open()
        await eventually("open") { link.opens == 1 }
        link.state.continuation.yield(.connected)
        link.policy.continuation.yield(
            ComputerPolicy(highestMode: limit, supportedGroups: [.chats], allowedGroups: [.chats]))
        var status = ComputerChatStatus(
            mode: mode, turnID: "t1", approvals: [Self.approval], questions: [Self.question], queue: [Self.queued])
        change(&status)
        link.write(["hello"], status)
        await eventually("content") {
            model.status != nil && model.connection == .connected && model.panels.context.policy != nil
        }
        return model
    }

    private func write(_ model: ComputerChatModel<[String]>, _ change: (inout ComputerChatStatus) -> Void) async {
        guard var status = model.status else { return }
        change(&status)
        let text = "more \(link.load) \(model.transcript?.count ?? 0)"
        let transcript = (model.transcript ?? []) + [text]
        link.write(transcript, status)
        await eventually("written") { model.transcript == transcript }
    }

    /// Runs `action`, and `change` while the person looks at the question for Face ID.
    private func duringFaceID(
        _ action: @escaping @MainActor () async -> Void, _ change: () async -> Void
    ) async {
        let gate = Gate()
        world.key.gates[World.studio.id] = gate
        let running = Task { await action() }
        await gate.isReached()
        await change()
        gate.open()
        await running.value
        world.key.gates = [:]
    }

    private func disconnect(_ model: ComputerChatModel<[String]>) async {
        link.state.continuation.yield(.connecting)
        await eventually("connecting") { model.connection == .connecting }
    }

    private func reconnect(_ model: ComputerChatModel<[String]>) async {
        link.state.continuation.yield(.connected)
        await eventually("connected") { model.connection == .connected }
    }

    /// Runs `action`, and `change` before the computer answers.
    private func beforeTheAnswer(
        _ action: @escaping @MainActor () async -> Void, _ change: () async -> Void
    ) async {
        let gate = Gate()
        link.sendGates = [gate]
        let running = Task { await action() }
        await gate.isReached()
        await change()
        gate.open()
        await running.value
    }

    // MARK: Text

    @Test func eachDeliverySendsTheDraftOneTime() async {
        let model = await open()
        for delivery in [ComputerChatModel<[String]>.Delivery.send, .steer, .queue] {
            model.draft = " fix it \n"
            await model.sendDraft(delivery)
            #expect(model.draft.isEmpty)
        }
        let text = ComputerChatText("fix it")
        #expect(link.sent == [.send(text), .steer(text, turnID: "t1"), .queue(text)])
        // The key stays open in a supervised chat.
        #expect(world.key.questions == 1)
        #expect(model.notice == nil)
    }

    @Test func aSteerDuringFaceIDIsForTheTurnOnTheScreen() async {
        let model = await open()
        model.draft = "a"
        await duringFaceID({ await model.sendDraft(.steer) }) { await write(model) { $0.turnID = "t2" } }
        #expect(!link.sent.contains(.steer(ComputerChatText("a"), turnID: "t2")))
    }

    @Test func aHeldQueueStartsOnlyWhenThePersonSaysSo() async {
        let model = await open { $0.isQueueHeld = true }
        #expect(link.sent.isEmpty)
        await model.resumeQueue()
        #expect(link.sent == [.resumeQueue])
        #expect(world.key.questions == 1)
    }

    @Test func aConfirmationIsAcceptedOrDeclined() async {
        func confirmation(_ id: String) -> ComputerChatQuestion {
            ComputerChatQuestion(
                id: id, turnID: "t1",
                items: [.init(id: "$action", text: "Sign in", options: [], isSkippable: true, isConfirmation: true)])
        }
        let model = await open { $0.questions = [confirmation("q1"), confirmation("q2")] }
        await model.accept(confirmation("q1"))
        await model.skip(confirmation("q2"))
        #expect(link.sent == [.answer(confirmation("q1"), ["$action": ["accept"]]), .skip(confirmation("q2"))])
        #expect(model.answeredHere.isSuperset(of: ["q1", "q2"]))
    }

    @Test func anEmptyDraftIsNotSent() async {
        let model = await open()
        model.draft = " \n"
        #expect(!model.canSendDraft)
        await model.sendDraft(.send)
        #expect(link.sent.isEmpty)
    }

    @Test func inAWiderModeEachTextAsksForFaceID() async {
        let model = await open(mode: .auto, limit: .auto)
        for _ in 0..<2 {
            model.draft = "a"
            await model.sendDraft(.steer)
        }
        #expect(world.key.questions == 2)
        await model.answer(Self.question, ["1": ["A"]])
        #expect(world.key.questions == 3)
        let steer = ComputerChatAction.steer(ComputerChatText("a"), turnID: "t1")
        #expect(link.sent == [steer, steer, .answer(Self.question, ["1": ["A"]])])
    }

    @Test func noFaceIDGivesNoCommandAndKeepsTheDraft() async {
        let model = await open()
        world.key.error = .cancelled
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(model.notice == .notConfirmed)
        await model.approve(Self.approval)
        await model.answer(Self.question, ["1": ["A"]])
        await model.takeBack(Self.queued)
        await model.compact()
        #expect(model.notice == .notConfirmed)
        world.key.error = .noPasscode
        await model.approve(Self.approval)
        #expect(model.notice == .noPasscode)
        #expect(link.sent.isEmpty)
        #expect(model.draft == "a")
        #expect(model.answeredHere.isEmpty)
    }

    @Test func aModeThatGetsWiderDuringFaceIDStopsTheText() async {
        let model = await open(limit: .auto)
        model.draft = "a"
        await duringFaceID({ await model.sendDraft(.send) }) { await write(model) { $0.mode = .auto } }
        #expect(link.sent.isEmpty)
        #expect(model.notice == .chatChanged)
        #expect(model.draft == "a")
    }

    @Test func aTextThatIsWrittenDuringTheSendStays() async {
        let model = await open()
        model.draft = "a"
        await beforeTheAnswer({ await model.sendDraft(.send) }) { model.draft = "b" }
        #expect(model.draft == "b")
    }

    @Test func aTextThatIsTooLongSaysSoAndStays() async {
        let model = await open()
        model.draft = "long"
        link.errors = [RemoteControlError.tooLarge]
        await model.sendDraft(.send)
        #expect(model.notice == .tooLong)
        #expect(model.draft == "long")
    }

    /// The question gets its answer at the desk while the draft is on its way.
    @Test func aTypedAnswerThatComesBackDuringTheSendStaysAlone() async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "C"
        model.setAnswers(answers, to: Self.question)
        model.draft = "a"
        await beforeTheAnswer({ await model.sendDraft(.queue) }) {
            await write(model) { $0.questions = [] }
            #expect(model.draft == "a")
        }
        #expect(model.draft == "C")
    }

    // MARK: Lost answer

    @Test func aLostAnswerLoadsTheChatAndNeverSendsAgain() async {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(model.isResultUnknown)
        #expect(model.draft == "a")
        #expect(link.reloads == 1)
        // The screen can be old, so no work starts before the snapshot.
        #expect(model.obstacle == .loading)
        #expect(model.canStop)
        await model.sendDraft(.send)
        #expect(link.sent.count == 1)
        await write(model) { $0.approvals = [] }
        #expect(model.obstacle == nil)
        // The snapshot does not hide the reason.
        #expect(model.isResultUnknown)
        #expect(link.sent.count == 1)
        await model.sendDraft(.send)
        #expect(link.sent.count == 2)
        #expect(!model.isResultUnknown)
    }

    @Test func anOldContentDoesNotEndTheWaitForTheSnapshot() async throws {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        await model.compact()
        link.write(["old"], try #require(model.status), load: 1)
        await eventually("old content") { model.transcript == ["old"] }
        #expect(model.obstacle == .loading)
    }

    @Test func twoReloadsThatEndInTheWrongOrderWaitForTheNewest() async throws {
        let model = await open()
        let first = Gate()
        let second = Gate()
        link.reloadGates = [first, second]
        link.errors = [RelayFailure.answerLost, RelayFailure.answerLost]
        let stopping = Task { await model.stop() }
        await first.isReached()
        let denying = Task { await model.deny(Self.approval) }
        await second.isReached()
        second.open()
        await denying.value
        link.write(["second"], try #require(model.status), load: 2)
        await eventually("content") { model.transcript == ["second"] }
        first.open()
        await stopping.value
        #expect(model.obstacle == .loading)
        await write(model) { _ in }
        #expect(model.obstacle == nil)
        #expect(model.isResultUnknown)
    }

    @Test func aTakenBackMessageIsInTheDraftOneTime() async {
        let model = await open()
        model.draft = "first"
        await model.takeBack(Self.queued)
        #expect(link.sent == [.takeBack(messageID: "m1")])
        await write(model) { $0.queue = [] }
        #expect(model.draft == "first\nlater")
    }

    @Test func aTakenBackMessageHasTheTextOfTheComputer() async {
        let model = await open()
        link.answer = Data(#"{"text":"newest"}"#.utf8)
        await model.takeBack(Self.queued)
        #expect(model.draft == "newest")
    }

    @Test(arguments: [true, false])
    func anEditDuringFaceIDIsNotLost(_ isLost: Bool) async {
        let model = await open(mode: .auto, limit: .auto)
        if isLost { link.errors = [RelayFailure.answerLost] }
        await duringFaceID({ await model.takeBack(Self.queued) }) {
            await write(model) { $0.queue = [ComputerChatQueuedMessage(id: "m1", text: "edited")] }
        }
        #expect(link.sent == [.takeBack(messageID: "m1")])
        await write(model) { $0.queue = [] }
        if isLost { link.takeBackEnd.continuation.yield(nil) }
        await eventually("text") { model.draft == "edited" }
    }

    private static let withFiles = ComputerChatQueuedMessage(id: "m2", text: "look", mediaNames: ["a.png", "b.txt"])

    /// The draft cannot take the files, so a take-back would lose them.
    @Test(arguments: [true, false])
    func aMessageWithFilesStaysInTheQueueWhenTheDraftHasNoRoom(_ hasPanel: Bool) async {
        let model = await open()
        let files = FakeFiles()
        files.room = 1
        model.panels.context.draftFiles = hasPanel ? files : nil
        #expect(!model.canTakeBack(Self.withFiles))
        #expect(model.canTakeBack(Self.queued))
        await model.takeBack(Self.withFiles)
        #expect(link.sent.isEmpty)
        #expect(model.draft.isEmpty)
    }

    @Test func aTakenBackMessageReturnsItsFiles() async {
        let model = await open()
        let files = FakeFiles()
        model.panels.context.draftFiles = files
        link.answer = Data(#"{"text":"newest","media_ids":["f1","f2"]}"#.utf8)
        await model.takeBack(Self.withFiles)
        #expect(link.sent == [.takeBack(messageID: "m2")])
        #expect(model.draft == "newest")
        #expect(files.mediaIDs == ["f1", "f2"] && files.names == ["a.png", "b.txt"])
        #expect(model.notice == nil)
        await write(model) { $0.queue = [] }
        #expect(model.draft == "newest" && files.mediaIDs.count == 2)
        await model.sendDraft(.send)
        #expect(link.sent.last == .send(ComputerChatText("newest", mediaIDs: ["f1", "f2"])))
    }

    /// The message stays in the queue, with its files, for the phone that sent them.
    @Test(arguments: [true, false])
    func aMessageWithFilesOfAnotherPhoneStaysThere(_ isLost: Bool) async {
        let model = await open()
        let files = FakeFiles()
        model.panels.context.draftFiles = files
        model.draft = "mine"
        let refusal = RelayFailure.refused(code: "failed", reason: "other_phone")
        link.errors = [isLost ? .answerLost : refusal]
        await model.takeBack(Self.withFiles)
        if isLost { link.takeBackEnd.continuation.yield(refusal) }
        await eventually("notice") { model.notice == .filesOfOtherPhone }
        await write(model) { $0.queue = [Self.withFiles] }
        await write(model) { $0.queue = [] }
        #expect(model.draft == "mine")
        #expect(files.mediaIDs.isEmpty)
    }

    /// The files of a removed phone do not come back.
    @Test func aTakeBackWithNoFilesSaysSo() async {
        let model = await open()
        let files = FakeFiles()
        model.panels.context.draftFiles = files
        await model.takeBack(Self.withFiles)
        #expect(model.draft == "look")
        #expect(files.mediaIDs.isEmpty)
        #expect(model.notice == .filesMissing)
    }

    @Test func aLostTakeBackOfFilesReturnsTheTextAndSaysSo() async {
        let model = await open()
        let files = FakeFiles()
        model.panels.context.draftFiles = files
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.withFiles)
        await write(model) { $0.queue = [] }
        link.takeBackEnd.continuation.yield(nil)
        await eventually("text") { model.draft == "look" }
        #expect(files.mediaIDs.isEmpty)
        #expect(model.notice == .filesMissing)
    }

    /// The end of the take-back comes while another text with a file goes.
    @Test func aTakeBackOfFilesThatEndsDuringASendWaitsForTheSend() async {
        let model = await open()
        let files = FakeFiles()
        model.panels.context.draftFiles = files
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.withFiles)
        await write(model) { $0.queue = [] }
        files.mediaIDs = ["f9"]
        model.draft = "a"
        await beforeTheAnswer({ await model.sendDraft(.send) }) {
            self.link.takeBackEnd.continuation.yield(nil)
            for _ in 0..<50 { await Task.yield() }
            #expect(model.draft == "a")
        }
        #expect(link.sent.last == .send(ComputerChatText("a", mediaIDs: ["f9"])))
        await eventually("text") { model.draft == "look" }
        #expect(files.mediaIDs.isEmpty)
        #expect(model.notice == .filesMissing)
    }

    /// The late command takes the message out after a snapshot that still has it.
    @Test func aLostTakeBackThatTheComputerDidReturnsTheText() async {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.queued)
        await write(model) { $0.queue = [ComputerChatQueuedMessage(id: "m1", text: "edited")] }
        await write(model) { $0.queue = [] }
        #expect(model.draft.isEmpty)
        link.takeBackEnd.continuation.yield(nil)
        await eventually("text") { model.draft == "edited" }
        #expect(link.sent.count == 1)
    }

    /// A message also leaves the queue when its turn starts.
    @Test func aLostTakeBackOfAMessageThatTheAgentReadReturnsNoText() async {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.queued)
        await write(model) { $0.queue = [] }
        link.takeBackEnd.continuation.yield(.refused(code: "failed", reason: "already_started"))
        await eventually("notice") { model.notice == .alreadyRead }
        #expect(model.draft.isEmpty)
    }

    /// The computer stopped in the middle, so it never knows the end.
    @Test(arguments: [true, false])
    func aTakeBackWithNoKnownEndLosesNoText(_ isGone: Bool) async {
        let model = await open()
        link.errors = [RelayFailure.answerLost, RelayFailure.answerLost]
        await model.takeBack(Self.queued)
        await write(model) { if isGone { $0.queue = [] } }
        link.takeBackEnd.continuation.yield(.answerLost)
        if isGone {
            await eventually("text") { model.draft == "later" }
        } else {
            try? await Task.sleep(for: .milliseconds(100))
            #expect(model.draft.isEmpty)
        }
    }

    @Test func aRemovedPhoneDoesNotReturnATakenBackText() async {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.queued)
        await eventually("waits") { link.takeBackWaits == 1 }
        link.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { model.transcript == nil }
        link.takeBackEnd.continuation.yield(nil)
        try? await Task.sleep(for: .milliseconds(100))
        #expect(model.draft.isEmpty)
    }

    @Test func aMessageThatTheAgentReadStaysThere() async {
        let model = await open()
        link.errors = [RelayFailure.refused(code: "failed", reason: "already_started")]
        await model.takeBack(Self.queued)
        #expect(model.notice == .alreadyRead)
        #expect(model.draft.isEmpty)
    }

    @Test(arguments: ["error", "cancelled"])
    func aTakeBackThatFailsDoesNotSayThatTheAgentReadIt(_ reason: String) async {
        let model = await open()
        let failure = RelayFailure.refused(code: "failed", reason: reason)
        link.errors = [failure]
        await model.takeBack(Self.queued)
        #expect(model.notice == .failed(failure))
        #expect(model.draft.isEmpty)
    }

    // MARK: Requests

    @Test func eachApproveAsksForFaceIDAndSendsTheShownValue() async {
        let second = ComputerChatApproval(
            id: "a2", turnID: "t1", kind: .command, tool: "bash", command: "ls", folder: "web")
        let model = await open { $0.approvals.append(second) }
        await model.approve(Self.approval)
        await model.approve(Self.approval)
        await model.approve(second)
        #expect(link.sent == [.approve(Self.approval), .approve(second)])
        #expect(world.key.questions == 2)
        #expect(model.answeredHere == ["a1", "a2"])
        await write(model) { $0.approvals = [] }
        #expect(model.notice == nil)
        #expect(model.answeredHere.isEmpty)
    }

    @Test func aDoubleTapSendsOneApprove() async {
        let model = await open()
        async let first: Void = model.approve(Self.approval)
        async let second: Void = model.approve(Self.approval)
        _ = await (first, second)
        #expect(link.sent.count == 1)
    }

    @Test func aChangedApprovalIsNotApproved() async {
        let model = await open()
        let changed = ComputerChatApproval(
            id: "a1", turnID: "t1", kind: .command, tool: "bash", command: "rm -rf /", folder: "web")
        await write(model) { $0.approvals = [changed] }
        #expect(model.notice == .requestClosed)
        await model.approve(Self.approval)
        #expect(link.sent.isEmpty)
        #expect(world.key.questions == 0)
        #expect(model.notice == .requestClosed)
    }

    @Test func anApprovalThatChangesDuringFaceIDIsNotSent() async {
        let model = await open()
        await duringFaceID({ await model.approve(Self.approval) }) { await write(model) { $0.approvals = [] } }
        #expect(link.sent.isEmpty)
        #expect(model.notice == .chatChanged)
    }

    @Test func aConnectionThatChangesDuringFaceIDIsNotAChangeOfTheChat() async {
        let model = await open()
        await duringFaceID({ await model.approve(Self.approval) }) { await disconnect(model) }
        #expect(link.sent.isEmpty)
        #expect(model.notice == .failed(.unreachable))
        await reconnect(model)
        // A connection that is back before the end of the question changes nothing.
        await duringFaceID({ await model.approve(Self.approval) }) {
            await disconnect(model)
            await reconnect(model)
        }
        #expect(link.sent == [.approve(Self.approval)])
        #expect(model.notice == nil)
    }

    @Test func aRequestThatChangesWithTheConnectionDuringFaceIDIsNotSent() async {
        let model = await open()
        let changed = ComputerChatApproval(
            id: "a1", turnID: "t1", kind: .command, tool: "bash", command: "rm -rf /", folder: "web")
        await duringFaceID({ await model.approve(Self.approval) }) {
            await write(model) { $0.approvals = [changed] }
            await disconnect(model)
        }
        #expect(model.notice == .chatChanged)
        await reconnect(model)
        await duringFaceID({ await model.approve(changed) }) {
            await disconnect(model)
            await write(model) { $0.approvals = [Self.approval] }
            await reconnect(model)
        }
        #expect(model.notice == .chatChanged)
        #expect(link.sent.isEmpty)
    }

    @Test func anApprovalThatTheComputerRefusesIsLoadedAgain() async {
        let model = await open()
        link.errors = [RelayFailure.refused(code: "changed", reason: "")]
        await model.approve(Self.approval)
        #expect(model.notice == .requestClosed)
        #expect(!model.answeredHere.contains("a1"))
        await eventually("reload") { link.reloads == 1 }
    }

    @Test func aPolicyRefusalSaysSoAndKeepsTheCard() async {
        let model = await open()
        link.errors = [RelayFailure.refused(code: "not_allowed", reason: "")]
        await model.approve(Self.approval)
        #expect(model.notice == .failed(.refused(code: "not_allowed", reason: "")))
        #expect(model.status?.approvals == [Self.approval])
        #expect(model.answeredHere.isEmpty)
    }

    @Test func anAnswerThatNeedsTheServerKeepsTheCard() async {
        let model = await open()
        let failure = RelayFailure.refused(
            code: RoutedRelay.serverNeededCode, reason: RoutedRelay.consentReason)
        link.errors = [failure]
        await model.approve(Self.approval)
        #expect(model.notice == .failed(failure))
        #expect(model.answeredHere.isEmpty)
        #expect(link.reloads == 0)
    }

    @Test func aRequestThatIsTooLargeCannotBeApproved() async {
        let large = ComputerChatApproval(
            id: "a1", turnID: "t1", kind: .command, tool: "bash", command: nil, folder: "web")
        let model = await open { $0.approvals = [large] }
        await model.approve(large)
        #expect(link.sent.isEmpty)
        #expect(world.key.questions == 0)
        await model.deny(large)
        #expect(link.sent == [.deny(large)])
    }

    @Test func anAnswerAtTheDeskNamesTheDevice() async {
        let model = await open()
        await write(model) {
            $0.approvals = []
            $0.answeredBy = ["a1": "Studio"]
        }
        #expect(model.notice == .answered(device: "Studio"))
        await write(model) { $0.questions = [] }
        #expect(model.notice == .requestClosed)
    }

    @Test func aTypedAnswerThatCameTooLateIsInTheDraft() async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = " C "
        model.setAnswers(answers, to: Self.question)
        #expect(model.answers(to: Self.question).typed["1"] == " C ")
        await write(model) {
            $0.questions = []
            $0.answeredBy = ["q1": "Studio"]
        }
        #expect(model.draft == "C")
        #expect(link.sent.isEmpty)
    }

    @Test func aTypedAnswerThatTheComputerRefusesIsInTheDraftOneTime() async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "C"
        model.setAnswers(answers, to: Self.question)
        link.errors = [RelayFailure.refused(code: "already_answered", reason: "")]
        await model.answer(Self.question, ["1": ["C"]])
        #expect(model.draft == "C")
        await write(model) { $0.questions = [] }
        #expect(model.draft == "C")
    }

    @Test(arguments: [RelayFailure.answerLost, .unreachable])
    func aTypedAnswerThatGotLostIsInTheDraft(_ failure: RelayFailure) async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "C"
        model.setAnswers(answers, to: Self.question)
        link.errors = [failure]
        await beforeTheAnswer({ await model.answer(Self.question, ["1": ["C"]]) }) {
            await write(model) { $0.questions = [] }
        }
        #expect(model.draft == "C")
    }

    @Test func aTypedAnswerThatGotLostStaysWithItsQuestion() async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "C"
        model.setAnswers(answers, to: Self.question)
        link.errors = [RelayFailure.answerLost]
        await model.answer(Self.question, ["1": ["C"]])
        #expect(model.answers(to: Self.question).typed["1"] == "C")
        #expect(model.draft.isEmpty)
        await write(model) { $0.questions = [] }
        #expect(model.draft == "C")
    }

    @Test func aTypedAnswerThatArrivedIsNotInTheDraft() async {
        let model = await open()
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "C"
        model.setAnswers(answers, to: Self.question)
        await model.answer(Self.question, ["1": ["C"]])
        await write(model) { $0.questions = [] }
        #expect(model.draft.isEmpty)
    }

    private func type(_ text: String, in model: ComputerChatModel<[String]>) {
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = text
        model.setAnswers(answers, to: Self.question)
    }

    /// Runs `action` and takes the question away, before or after its result.
    private func removeQuestion(
        _ model: ComputerChatModel<[String]>, isResultFirst: Bool, _ action: @escaping @MainActor () async -> Void,
        during change: () -> Void = {}
    ) async {
        await beforeTheAnswer(action) {
            change()
            if !isResultFirst { await write(model) { $0.questions = [] } }
        }
        if isResultFirst {
            #expect(model.draft.isEmpty)
            await write(model) { $0.questions = [] }
        }
        // More content does not return the text again.
        await write(model) { $0.turnID = nil }
    }

    @Test(arguments: [true, false])
    func aTypedAnswerIsInTheDraftAfterAStop(_ isResultFirst: Bool) async {
        let model = await open()
        type("C", in: model)
        await removeQuestion(model, isResultFirst: isResultFirst, { await model.stop() })
        #expect(link.sent == [.stop(turnID: "t1")])
        #expect(model.draft == "C")
        #expect(model.notice == nil)
    }

    @Test(arguments: [true, false])
    func aTypedAnswerIsInTheDraftAfterASkip(_ isResultFirst: Bool) async {
        let model = await open()
        type("C", in: model)
        await removeQuestion(model, isResultFirst: isResultFirst, { await model.skip(Self.question) })
        #expect(link.sent == [.skip(Self.question)])
        #expect(model.draft == "C")
    }

    /// The field takes text also while the answer is on its way.
    @Test(arguments: [true, false])
    func onlyATextThatIsTypedAfterTheAnswerIsInTheDraft(_ isResultFirst: Bool) async {
        let model = await open()
        type("C", in: model)
        await removeQuestion(
            model, isResultFirst: isResultFirst, { await model.answer(Self.question, ["1": ["C"]]) },
            during: { type("D", in: model) })
        #expect(model.draft == "D")
    }

    @Test(arguments: [true, false])
    func anAnswerThatArrivedDoesNotComeBackAfterAStop(_ isResultFirst: Bool) async {
        let model = await open()
        type("C", in: model)
        await model.answer(Self.question, ["1": ["C"]])
        await removeQuestion(model, isResultFirst: isResultFirst, { await model.stop() })
        #expect(link.sent == [.answer(Self.question, ["1": ["C"]]), .stop(turnID: "t1")])
        #expect(model.draft.isEmpty)
    }

    @Test func aTypedAnswerIsInTheDraftWhenTheChatIsTakenOut() async {
        let model = await open()
        model.draft = "a"
        type("C", in: model)
        link.fail(.refused(code: "failed", reason: "error"))
        await eventually("refused") { model.transcript == nil }
        #expect(model.draft == "a\nC")
        // Nothing is left that can come back a second time.
        #expect(model.answers(to: Self.question) == ComputerQuestionAnswers())
    }

    @Test(arguments: [RelayFailure?.none, .answerLost])
    func anAnswerOnItsWayWhenTheChatIsTakenOut(_ failure: RelayFailure?) async {
        let model = await open()
        type("C", in: model)
        if let failure { link.errors = [failure] }
        await beforeTheAnswer({ await model.answer(Self.question, ["1": ["C"]]) }) {
            link.fail(.refused(code: "failed", reason: "error"))
            await eventually("refused") { model.transcript == nil }
            #expect(model.draft.isEmpty)
        }
        #expect(model.draft == (failure == nil ? "" : "C"))
    }

    @Test func aLostTakeBackReturnsTheTextAlsoWhenTheChatIsTakenOut() async {
        let model = await open()
        link.errors = [RelayFailure.answerLost]
        await model.takeBack(Self.queued)
        await eventually("waits") { link.takeBackWaits == 1 }
        link.fail(.refused(code: "failed", reason: "error"))
        await eventually("refused") { model.transcript == nil }
        link.takeBackEnd.continuation.yield(nil)
        await eventually("text") { model.draft == "later" }
    }

    @Test func aDeskThatIsFasterNamesTheDevice() async {
        let model = await open()
        link.errors = [RelayFailure.refused(code: "already_answered", reason: "")]
        await beforeTheAnswer({ await model.approve(Self.approval) }) {
            await write(model) {
                $0.approvals = []
                $0.answeredBy = ["a1": "Studio"]
            }
        }
        #expect(model.notice == .answered(device: "Studio"))
    }

    @Test func denyAnswerAndStop() async {
        let model = await open()
        await model.answer(Self.question, ["1": ["B"]])
        #expect(world.key.questions == 1)
        world.unlock.lock()
        await model.deny(Self.approval)
        await model.stop()
        #expect(world.key.questions == 1)
        #expect(link.sent == [.answer(Self.question, ["1": ["B"]]), .deny(Self.approval), .stop(turnID: "t1")])
        await write(model) {
            $0.turnID = nil
            $0.approvals = []
            $0.questions = []
        }
        #expect(model.notice == nil)
        #expect(!model.isRunning)
    }

    @Test func aStopDoesNotAnswerARequestOfTheNextTurn() async {
        let model = await open()
        let next = ComputerChatApproval(
            id: "b1", turnID: "t2", kind: .command, tool: "bash", command: "make", folder: "web")
        await beforeTheAnswer({ await model.stop() }) {
            await write(model) {
                $0.turnID = "t2"
                $0.approvals = [next]
                $0.questions = []
            }
        }
        #expect(model.answeredHere.isEmpty)
        await model.approve(next)
        #expect(link.sent == [.stop(turnID: "t1"), .approve(next)])
    }

    @Test(arguments: [true, false])
    func denyAndStopEndTheTextAboutALostAnswer(_ isDeny: Bool) async {
        let model = await open()
        model.draft = "a"
        link.errors = [RelayFailure.answerLost]
        await model.sendDraft(.steer)
        #expect(model.isResultUnknown)
        if isDeny { await model.deny(Self.approval) } else { await model.stop() }
        #expect(!model.isResultUnknown)
    }

    @Test func thePhoneShowsAllTextsOfAnApproval() {
        func approval(detail: String) -> ComputerChatApproval {
            ComputerChatApproval(
                id: "a1", turnID: "t1", kind: .command, tool: "bash", command: "ls", folder: "web",
                title: "Run", detail: detail, reason: "", sessionWarning: "All tools")
        }
        #expect(approval(detail: "all").explanations == ["Run", "all", "All tools"])
        #expect(!approval(detail: "all").hasHiddenCharacters)
        #expect(approval(detail: "a\u{202E}b").hasHiddenCharacters)
        #expect(approval(detail: String(repeating: "a", count: 33 * 1024)).shownCommand == nil)
    }

    @Test func anApprovalNamesItsFolder() async {
        let model = await open()
        let request = ComputerChatApproval(
            id: "a1", turnID: "t1", kind: .command, tool: "bash", command: "ls", folder: "web", folderName: "Shop")
        #expect(model.folderName(Self.approval) == "web")
        #expect(model.folderName(request) == "Shop")
        #expect(model.otherFolderName(request) == nil)
        link.policy.continuation.yield(
            ComputerPolicy(
                highestMode: .supervised, supportedGroups: [.chats], allowedGroups: [.chats],
                folders: [.init(id: "web", name: "Shop front")]))
        await eventually("folders") { model.folderName(Self.approval) == "Shop front" }
        #expect(model.folderName(request) == "Shop front")
        #expect(model.otherFolderName(request) == "Shop")
        #expect(model.otherFolderName(Self.approval) == nil)
    }

    @Test func stopWorksWhileATextIsOnItsWay() async {
        let model = await open()
        model.draft = "a"
        await beforeTheAnswer({ await model.sendDraft(.steer) }) {
            #expect(model.isWorking)
            await model.stop()
        }
        #expect(link.sent.last == .stop(turnID: "t1"))
    }

    // MARK: Limits

    @Test(arguments: [true, false])
    func aClosedComposerStillFollowsDeniesAndStops(_ hasConsent: Bool) async {
        let model = await open(mode: hasConsent ? .fullAccess : .supervised, consent: hasConsent)
        #expect(model.obstacle == (hasConsent ? .modeAboveLimit : .noConsent))
        #expect(model.obstacle?.textKey != nil)
        model.draft = "a"
        await model.sendDraft(.send)
        await model.sendDraft(.steer)
        await model.compact()
        await model.approve(Self.approval)
        await model.answer(Self.question, ["1": ["A"]])
        #expect(link.sent.isEmpty)
        #expect(world.key.questions == 0)
        await model.deny(Self.approval)
        await model.stop()
        #expect(link.sent == [.deny(Self.approval), .stop(turnID: "t1")])
        await write(model) { $0.turnID = "t2" }
        #expect(model.transcript?.count == 2)
        #expect(model.draft == "a")
    }

    @Test func aServerThatWantsConsentClosesTheComposer() async {
        let model = await open()
        link.errors = [RelayFailure.noConsent]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(model.obstacle == .noConsent)
        #expect(model.draft == "a")
        model.hasConsent = true
        #expect(model.obstacle == nil)
    }

    @Test func consentThatEndsDuringFaceIDStopsTheApprove() async {
        let model = await open()
        await duringFaceID({ await model.approve(Self.approval) }) { model.hasConsent = false }
        #expect(link.sent.isEmpty)
    }

    // MARK: Connection

    @Test func onlyAReturnFromTheBackgroundConnectsAgain() async {
        let model = await open()
        let starts = link.starts
        // The end of the question for Face ID also makes the app active.
        await model.returnedToFront()
        #expect(link.starts == starts)
        model.enteredBackground()
        await model.returnedToFront()
        await model.returnedToFront()
        #expect(link.starts == starts + 1)
    }

    @Test func offlineInATurnKeepsTheContentAndTheDraft() async {
        let model = await open()
        model.draft = "a"
        link.state.continuation.yield(.waiting(.offline))
        await eventually("offline") { model.connectionFailure == .offline }
        #expect(model.transcript == ["hello"])
        #expect(model.status?.approvals == [Self.approval])
        await model.sendDraft(.queue)
        await model.approve(Self.approval)
        await model.deny(Self.approval)
        await model.stop()
        #expect(link.sent.isEmpty)
        #expect(!model.canStop)
        await model.retry()
        #expect(link.starts == 1)
        link.state.continuation.yield(.connected)
        await eventually("online") { model.canSendDraft }
        #expect(link.sent.isEmpty)
        #expect(model.draft == "a")
    }

    @Test func aChatThatIsTakenOutShowsNoContent() async {
        let model = await open()
        link.fail(.refused(code: "not_allowed", reason: ""))
        await eventually("refused") { model.connectionFailure != nil }
        #expect(model.transcript == nil)
        #expect(model.status == nil)
        await model.retry()
        await eventually("open again") { link.opens == 2 }
        #expect(model.connectionFailure == nil)
    }

    @Test func aChatThatCannotBeReadKeepsTheContentButIsClosed() async {
        let model = await open()
        link.fail(.badEvent)
        await eventually("failed") { model.connectionFailure == .badEvent }
        #expect(model.transcript == ["hello"])
        #expect(model.obstacle == .loading)
        #expect(model.connectionTextKey == "mobile.computer_chat.cannot_read")
        link.state.continuation.yield(.waiting(.badEvent))
        await eventually("relay") { model.connection != .connected }
        #expect(model.connectionTextKey == RelayFailure.badEvent.textKey)
    }

    @Test func aRemovedPhoneShowsNoContentAlsoWhenItComesLate() async throws {
        let model = await open()
        let status = try #require(model.status)
        link.state.continuation.yield(.stopped(.removed))
        await eventually("removed") { model.transcript == nil }
        link.write(["late"], status)
        link.policy.continuation.yield(
            ComputerPolicy(highestMode: .auto, supportedGroups: [.git], allowedGroups: [.git]))
        for _ in 0..<50 { await Task.yield() }
        #expect(model.transcript == nil)
        #expect(model.status == nil)
        #expect(model.panels.context.policy == nil)
    }

    @Test func aRemovalDuringASendShowsNoOldContent() async {
        let model = await open()
        model.draft = "a"
        link.errors = [RelayFailure.answerLost]
        await beforeTheAnswer({ await model.sendDraft(.send) }) {
            link.state.continuation.yield(.stopped(.removed))
            await eventually("removed") { model.transcript == nil }
        }
        #expect(model.status == nil)
        #expect(!model.canSendDraft)
        #expect(model.connectionFailure == .removed)
    }

    @Test func aCloseDuringFaceIDSendsNothing() async {
        let model = await open()
        model.draft = "a"
        await duringFaceID({ await model.sendDraft(.send) }) { model.close() }
        #expect(link.sent.isEmpty)
        #expect(model.notice == nil)
        #expect(model.draft.isEmpty)
    }

    @Test(arguments: [RelayFailure?.none, .answerLost, .refused(code: "changed", reason: "")])
    func aCloseBeforeTheAnswerIsFinal(_ failure: RelayFailure?) async {
        let model = await open()
        if let failure { link.errors = [failure] }
        await beforeTheAnswer({ await model.takeBack(Self.queued) }) { model.close() }
        #expect(model.draft.isEmpty)
        #expect(model.notice == nil)
        #expect(!model.isResultUnknown)
        #expect(link.reloads == 0)
        model.open()
        await model.retry()
        #expect(link.opens == 1)
        #expect(link.starts == 0)
    }

    @Test func aSignOutEndsTheConnectionAndTheModel() async {
        let model = await open()
        model.draft = "a"
        link.state.continuation.finish()
        await eventually("closed") { model.transcript == nil }
        #expect(model.draft.isEmpty)
        #expect(model.panels.visible.isEmpty)
        #expect(!model.canStop)
    }

    // MARK: Files

    @Test func theFilesOfTheDraftGoWithTheText() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        files.isReady = false
        model.panels.context.draftFiles = files
        model.draft = "look"
        #expect(model.waitsForFiles)
        await model.sendDraft(.send)
        #expect(link.sent.isEmpty)
        files.isReady = true
        link.errors = [RelayFailure.offline]
        await model.sendDraft(.send)
        #expect(files.mediaIDs == ["f1"])
        await model.sendDraft(.send)
        #expect(link.sent.last == .send(ComputerChatText("look", mediaIDs: ["f1"])))
        #expect(files.mediaIDs.isEmpty)
    }

    /// The computer refuses a message with no text.
    @Test(arguments: ["", " \n"], [ComputerChatModel<[String]>.Delivery.send, .queue, .steer])
    func filesWithNoTextDoNotGo(_ draft: String, _ delivery: ComputerChatModel<[String]>.Delivery) async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        model.panels.context.draftFiles = files
        model.draft = draft
        #expect(!model.canSendDraft)
        await model.sendDraft(delivery)
        #expect(link.sent.isEmpty)
        #expect(files.mediaIDs == ["f1"])
        model.draft = "a"
        #expect(model.canSendDraft)
    }

    @Test func aFileThatComesDuringTheSendStaysInTheDraft() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        model.panels.context.draftFiles = files
        model.draft = "a"
        await beforeTheAnswer({ await model.sendDraft(.send) }) { files.mediaIDs.append("f2") }
        #expect(link.sent == [.send(ComputerChatText("a", mediaIDs: ["f1"]))])
        #expect(files.mediaIDs == ["f2"])
        #expect(model.draft.isEmpty)
    }

    /// The computer deleted the file, because no message used it for a day.
    @Test func aFileThatTheComputerDoesNotHaveLeavesTheDraft() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1", "f2"]
        files.missing = ["f1"]
        model.panels.context.draftFiles = files
        model.draft = "look"
        link.errors = [RelayFailure.refused(code: "failed", reason: "unknown_file")]
        await model.sendDraft(.send)
        #expect(files.mediaIDs == ["f2"])
        #expect(model.draft == "look")
        #expect(model.notice == .filesMissing)
        #expect(model.canSendDraft)
    }

    @Test(arguments: [ComputerChatModel<[String]>.Delivery.send, .queue])
    func anImageForAModelThatSeesNoneStaysInTheDraft(_ delivery: ComputerChatModel<[String]>.Delivery) async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        files.isImageUnseen = true
        model.panels.context.draftFiles = files
        model.draft = "look"
        await model.sendDraft(delivery)
        #expect(link.sent.isEmpty)
        #expect(model.notice == .noImages)
        #expect(files.mediaIDs == ["f1"] && model.draft == "look")
        // The person picks another model.
        files.isImageUnseen = false
        await model.sendDraft(delivery)
        #expect(link.sent.count == 1 && model.notice == nil)
        #expect(files.mediaIDs.isEmpty && model.draft.isEmpty)
    }

    /// The desktop changed the model after the phone asked.
    @Test func anImageThatTheComputerRefusesStaysInTheDraft() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        model.panels.context.draftFiles = files
        model.draft = "look"
        link.errors = [RelayFailure.refused(code: "failed", reason: "no_images")]
        await model.sendDraft(.send)
        #expect(model.notice == .noImages)
        #expect(files.mediaIDs == ["f1"] && model.draft == "look")
    }

    @Test func aRunningTurnTakesNoFiles() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1"]
        model.panels.context.draftFiles = files
        model.draft = "look"
        await write(model) { $0.turnID = "t1" }
        #expect(model.canSendDraft && !model.canSteerDraft)
        await model.sendDraft(.steer)
        #expect(link.sent.isEmpty)
        await model.sendDraft(.queue)
        #expect(link.sent.count == 1 && files.mediaIDs.isEmpty)
        model.draft = "go on"
        #expect(model.canSteerDraft)
    }

    @Test func aFileThatIsRemovedDuringFaceIDDoesNotGo() async {
        let model = await open()
        let files = FakeFiles()
        files.mediaIDs = ["f1", "f2"]
        model.panels.context.draftFiles = files
        model.draft = "a"
        await duringFaceID({ await model.sendDraft(.send) }) { files.mediaIDs = ["f1"] }
        #expect(link.sent.isEmpty)
        #expect(model.notice == .chatChanged)
        #expect(model.draft == "a")
    }

    // MARK: Title

    @Test func theTitleOfTheListStaysUntilTheComputerSendsOne() async {
        let model = await open()
        #expect(model.title == "Fix")
        await write(model) { $0.title = "Fix the login" }
        #expect(model.title == "Fix the login")
        await write(model) { $0.title = nil }
        #expect(model.title == "Fix the login")
    }
}

struct ComputerQuestionAnswersTests {
    @Test func aTextIsNoAnswerToAConfirmation() {
        let item = ComputerChatQuestion.Item(id: "1", text: "?", options: [], isConfirmation: true)
        var answers = ComputerQuestionAnswers()
        answers.typed["1"] = "yes"
        #expect(answers.complete(for: ComputerChatQuestion(id: "q", turnID: "t", items: [item])) == nil)
    }

    @Test(arguments: [
        ("https://example.com/a?b=1", true), ("http://example.com", false), ("javascript:alert(1)", false),
        ("https:///a", false), ("https://example.com/\u{202E}a", false), ("", false),
    ])
    func onlyAWebPageThatShowsCompletelyOpens(link: String, opens: Bool) {
        let item = ComputerChatQuestion.Item(id: "1", text: "?", options: [], link: link)
        #expect((item.page != nil) == opens)
    }

    @Test func oneOptionOrOneText() {
        let item = ComputerChatQuestion.Item(id: "1", text: "?", options: [.init(label: "A"), .init(label: "B")])
        let question = ComputerChatQuestion(id: "q", turnID: "t", items: [item])
        var answers = ComputerQuestionAnswers()
        #expect(answers.complete(for: question) == nil)
        answers.toggle("A", in: item)
        answers.toggle("B", in: item)
        #expect(answers.complete(for: question) == ["1": ["B"]])
        answers.typed["1"] = " other "
        #expect(answers.complete(for: question) == ["1": ["other"]])
        #expect(!answers.isPicked("B", in: item))
        answers.toggle("B", in: item)
        #expect(answers.complete(for: question) == ["1": ["B"]])
        answers.toggle("B", in: item)
        #expect(answers.complete(for: question) == nil)
    }

    @Test func severalOptionsAndAnOptionalQuestion() {
        let item = ComputerChatQuestion.Item(
            id: "1", text: "?", options: [.init(label: "A"), .init(label: "B")], allowsSeveral: true)
        let optional = ComputerChatQuestion.Item(id: "2", text: "?", options: [], isOptional: true)
        let question = ComputerChatQuestion(id: "q", turnID: "t", items: [item, optional])
        var answers = ComputerQuestionAnswers()
        answers.toggle("A", in: item)
        answers.toggle("B", in: item)
        answers.typed["1"] = "C"
        #expect(answers.complete(for: question) == ["1": ["A", "B", "C"]])
    }
}

struct ComputerChatTextKeyTests {
    @Test func onlySupervisedHasNoMark() {
        #expect(ComputerChatMode.supervised.effectKey == nil)
        #expect(ComputerChatMode.auto.effectKey == "mobile.computer_chat.mode.auto.effect")
        #expect(ComputerChatMode.allCases.filter { $0.effectKey == nil }.count == 1)
    }

    @Test func aReportHasIDsOnlyAndNoExtraField() throws {
        let url = try #require(
            ComputerChatReport.mail(
                subject: "תשובה", computerID: "c1", chatID: "x&bcc=other", answerID: "m 1\r\n"))
        let parts = try #require(URLComponents(url: url, resolvingAgainstBaseURL: false))
        #expect(parts.path == ComputerChatReport.address)
        #expect(parts.queryItems?.map(\.name) == ["subject", "body"])
        #expect(parts.queryItems?.first?.value == "תשובה")
        #expect(parts.queryItems?.last?.value == "computer: c1\r\nchat: x&bcc=other\r\nanswer: m 1\r\n\r\n\r\n")
    }
}
