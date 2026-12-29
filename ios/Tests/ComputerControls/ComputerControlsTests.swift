import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerControlsTests {
    let computer = FakeControlsComputer()
    let faceID = FakeControlsConfirming()
    let controls: ComputerControls

    init() { controls = ComputerControls(computer: computer, confirming: faceID) }

    private var plan: ComputerProposedPlan { get throws { try #require(controls.state?.plan) } }

    // MARK: Mode

    @Test func aNarrowerModeGoesOutAtOnce() async {
        computer.current.settings.mode = .auto
        await controls.load()
        await controls.change(.mode(.supervised))
        #expect(computer.sent == [.change(.mode(.supervised))])
        #expect(faceID.asked == [.openKey])
        #expect(controls.state?.settings.mode == .supervised)
        #expect(controls.question == nil)
    }

    @Test func aWiderModeShowsItsEffectAndNeedsFaceID() async throws {
        await controls.load()
        await controls.change(.mode(.auto))
        let question = try #require(controls.question)
        #expect(question == .init(from: .supervised, to: .auto))
        #expect(computer.sent.isEmpty && faceID.asked.isEmpty)
        await controls.confirmQuestion(question)
        #expect(faceID.asked == [.askAgain])
        #expect(computer.sent == [.change(.mode(.auto))])
        #expect(controls.state?.settings.mode == .auto)
        await controls.confirmQuestion(question)
        #expect(computer.sent.count == 1)
    }

    @Test func noFaceIDSendsNothing() async throws {
        await controls.load()
        for (error, problem) in [
            (ComputerControlsConfirmError.cancelled, ComputerControlsProblem.notConfirmed), (.noPasscode, .noPasscode),
        ] {
            faceID.error = error
            await controls.change(.mode(.auto))
            await controls.confirmQuestion(try #require(controls.question))
            #expect(controls.problem == problem)
            #expect(!controls.isWorking)
        }
        #expect(computer.sent.isEmpty)
    }

    @Test func aModeAboveTheLimitIsNotOffered() async {
        await controls.load()
        #expect(controls.isAboveLimit(.fullAccess))
        #expect(controls.modes.contains(.fullAccess))
        #expect(!controls.canChange(.mode(.fullAccess)))
        await controls.change(.mode(.fullAccess))
        #expect(controls.question == nil && computer.sent.isEmpty)
    }

    @Test func aChatAboveTheLimitCanGoDown() async {
        computer.current.settings.mode = .fullAccess
        computer.access?.highestMode = .supervised
        await controls.load()
        #expect(controls.feedbackBlock == .modeAboveLimit)
        await controls.change(.mode(.supervised))
        #expect(controls.state?.settings.mode == .supervised)
        #expect(controls.feedbackBlock == nil)
    }

    @Test func theLimitFallsDuringFaceID() async throws {
        await controls.load()
        await controls.change(.mode(.auto))
        faceID.questions.isOn = true
        let question = try #require(controls.question)
        let confirming = Task { await controls.confirmQuestion(question) }
        await faceID.questions.waitFor()
        computer.access?.highestMode = .supervised
        faceID.questions.release()
        await confirming.value
        #expect(controls.problem == .modeAboveLimit)
        #expect(computer.sent.isEmpty)
    }

    @Test func aStepDownThatBecameAStepUpIsNotSent() async {
        computer.access?.highestMode = .fullAccess
        computer.current.settings.mode = .fullAccess
        await controls.load()
        faceID.questions.isOn = true
        let changing = Task { await controls.change(.mode(.auto)) }
        await faceID.questions.waitFor()
        // The desk makes the chat stricter while the key opens.
        computer.current.settings.mode = .supervised
        await controls.load()
        faceID.questions.release()
        await changing.value
        #expect(controls.problem == .changed)
        #expect(computer.sent.isEmpty)
    }

    @Test func aQuestionEndsWhenTheDeskChangesTheMode() async throws {
        await controls.load()
        await controls.change(.mode(.auto))
        let question = try #require(controls.question)
        computer.current.settings.mode = .autoAcceptEdits
        await controls.load()
        #expect(controls.question == nil)
        await controls.confirmQuestion(question)
        #expect(controls.problem == .changed && computer.sent.isEmpty && faceID.asked.isEmpty)
    }

    /// SwiftUI closes the dialog before the task of its button runs.
    @Test func theDialogClosesBeforeTheCommand() async throws {
        await controls.load()
        await controls.change(.mode(.auto))
        let question = try #require(controls.question)
        controls.cancelQuestion()
        await controls.confirmQuestion(question)
        #expect(computer.sent == [.change(.mode(.auto))])
    }

    // MARK: Other settings

    @Test func eachSettingGoesOutOneTime() async {
        await controls.load()
        for change in [
            ComputerControlChange.effort("high"), .fastAnswers(true), .planMode(false), .effort(nil),
        ] {
            await controls.change(change)
            await controls.change(change)
        }
        #expect(
            computer.sent == [
                .change(.effort("high")), .change(.fastAnswers(true)), .change(.planMode(false)), .change(.effort(nil)),
            ])
        #expect(controls.state == computer.current)
    }

    @Test func onlyWhatTheModelHasIsOffered() async {
        computer.current.settings.model = "kiro/auto"
        computer.current.settings.isPlanning = false
        await controls.load()
        #expect(controls.modes == [.supervised, .fullAccess])
        for change in [
            ComputerControlChange.effort("high"), .fastAnswers(true), .planMode(true), .mode(.auto), .model("x"),
        ] {
            #expect(!controls.canChange(change))
        }
        #expect(controls.canChange(.model("codex-cli/gpt")))
        // The computer no longer lists the model.
        computer.current.settings.model = "gone"
        await controls.load()
        #expect(controls.model == nil && !controls.canChange(.mode(.auto)) && !controls.canChange(.planMode(true)))
        computer.current.settings.mode = .auto
        await controls.load()
        #expect(controls.modes == [.supervised, .autoAcceptEdits, .auto])
        #expect(controls.canChange(.mode(.supervised)))
        computer.current.settings.model = nil
        await controls.load()
        #expect(controls.canChange(.mode(.fullAccess)) == !controls.isAboveLimit(.fullAccess))
        #expect(controls.modes == ComputerChatMode.allCases)
    }

    @Test func aSecondCommandWaitsForTheFirst() async {
        await controls.load()
        computer.commands.isOn = true
        let first = Task { await controls.change(.fastAnswers(true)) }
        await computer.commands.waitFor()
        #expect(controls.isWorking && !controls.canChange(.effort("high")))
        await controls.change(.effort("high"))
        computer.commands.release()
        await first.value
        #expect(computer.sent == [.change(.fastAnswers(true))])
    }

    // MARK: Loads

    @Test func onlyTheNewestLoadCounts() async {
        computer.states.isOn = true
        let old = Task { await controls.load() }
        await computer.states.waitFor(1)
        computer.current.settings.mode = .auto
        let new = Task { await controls.load() }
        await computer.states.waitFor(2)
        computer.states.release(1)
        await new.value
        computer.states.release()
        await old.value
        #expect(controls.state?.settings.mode == .auto)
    }

    @Test func aLoadFromBeforeTheCommandDoesNotUndoIt() async {
        await controls.load()
        computer.states.isOn = true
        let old = Task { await controls.load() }
        await computer.states.waitFor(1)
        let changing = Task { await controls.change(.fastAnswers(true)) }
        await computer.states.waitFor(2)
        computer.states.release()
        await old.value
        #expect(controls.state?.settings.isFast == true)
        computer.states.release()
        await changing.value
        #expect(controls.state?.settings.isFast == true)
    }

    @Test func aFailedLoadKeepsTheContentAsReadOnly() async {
        await controls.load()
        computer.stateError = ComputerControlsError.notSent
        await controls.load()
        #expect(controls.state == computer.current)
        #expect(controls.block == .oldState && !controls.canChange(.fastAnswers(true)))
        computer.stateError = nil
        await controls.load()
        #expect(controls.block == nil)
        computer.access?.isConnected = false
        #expect(controls.block == .offline)
    }

    // MARK: Lost answers and refusals

    @Test func aLostAnswerKeepsItsReasonAfterTheLoad() async {
        await controls.load()
        computer.losesAnswer = true
        await controls.change(.fastAnswers(true))
        #expect(controls.problem == .answerLost)
        #expect(computer.sent.count == 1)
        // The load shows what the computer did.
        #expect(controls.state?.settings.isFast == true && controls.block == nil)
        await controls.load()
        #expect(controls.problem == .answerLost)
        controls.closeProblem()
        #expect(controls.problem == nil)
    }

    @Test func noCommandGoesOutBeforeTheLoadAfterALostAnswer() async {
        await controls.load()
        computer.losesAnswer = true
        computer.stateError = ComputerControlsError.notSent
        await controls.change(.fastAnswers(true))
        #expect(controls.problem == .answerLost && controls.block == .oldState)
        await controls.change(.fastAnswers(true))
        #expect(computer.sent.count == 1)
    }

    @Test func aRefusalKeepsItsReason() async {
        await controls.load()
        computer.commandError = ComputerControlsError.refused("mode_above_limit")
        await controls.change(.fastAnswers(true))
        #expect(controls.problem == .modeAboveLimit)
        #expect(controls.state?.settings.isFast == false)
    }

    @Test(arguments: [
        ("not_allowed", ComputerControlsProblem.notAllowed), ("mode_above_limit", .modeAboveLimit),
        ("full_access_off", .fullAccessOff), ("effort_not_supported", .notSupported),
        ("fast_not_supported", .notSupported), ("mode_not_supported", .notSupported),
        ("plan_not_supported", .notSupported), ("model_not_found", .modelGone), ("old_plan", .oldPlan),
        ("plan_too_long", .planTooLong), ("bad_answer", .other),
        ("busy", .busy), ("session_off", .sessionOff), ("not_offered", .notOffered), ("not_waiting", .notWaiting),
        ("not_saved", .notSaved), ("consent", .noServer), ("server_needed", .serverNeeded), ("invalid", .other),
    ])
    func eachCodeHasItsReason(code: String, problem: ComputerControlsProblem) {
        #expect(ComputerControlsProblem(ComputerControlsError.refused(code)) == problem)
        #expect(ComputerControlsProblem(CancellationError()) == .answerLost)
    }

    @Test func thePermissionEndsDuringFaceID() async {
        await controls.load()
        controls.feedback = "Less."
        faceID.questions.isOn = true
        let changing = Task { await controls.change(.fastAnswers(true)) }
        await faceID.questions.waitFor()
        computer.access = nil
        #expect(controls.state == nil)
        faceID.questions.release()
        await changing.value
        #expect(controls.problem == .notAllowed)
        #expect(computer.sent.isEmpty)
        await controls.load()
        #expect(controls.problem == nil && controls.feedback.isEmpty && computer.loads == 1)
    }

    @Test func thePermissionEndsDuringACommand() async {
        await controls.load()
        computer.commands.isOn = true
        let changing = Task { await controls.change(.fastAnswers(true)) }
        await computer.commands.waitFor()
        computer.access = nil
        computer.commands.release()
        await changing.value
        #expect(controls.state == nil && !controls.isWorking)
        computer.access = ComputerControlsAccess(highestMode: .auto)
        // Nothing of the time before stays.
        #expect(controls.state == nil && controls.block == .oldState)
    }

    // MARK: Plan

    @Test func approveStartsThePlanInThePickedMode() async throws {
        await controls.load()
        #expect(controls.planMode == .supervised)
        controls.planMode = .auto
        await controls.approve(try plan, mode: controls.planMode)
        #expect(computer.sent == [.approve("p1", .auto)])
        #expect(faceID.asked == [.askAgain])
        #expect(controls.state?.plan == nil && controls.state?.settings.isPlanning == false)
    }

    @Test func thePlanModeStaysInTheLimit() async throws {
        computer.current.settings.mode = .fullAccess
        await controls.load()
        #expect(controls.planMode == .auto)
        controls.planMode = .auto
        computer.access?.highestMode = .autoAcceptEdits
        #expect(controls.planMode == .autoAcceptEdits)
        await controls.approve(try plan, mode: .auto)
        #expect(controls.problem == .modeAboveLimit)
        #expect(computer.sent.isEmpty && faceID.asked.isEmpty)
    }

    @Test func anOldPlanGetsNoAnswer() async throws {
        await controls.load()
        let old = try plan
        faceID.questions.isOn = true
        let approving = Task { await controls.approve(old, mode: .auto) }
        await faceID.questions.waitFor()
        computer.current.plan = ComputerProposedPlan(id: "p2", markdown: "# Other plan")
        await controls.load()
        faceID.questions.release()
        await approving.value
        #expect(controls.problem == .oldPlan)
        controls.feedback = "Less."
        await controls.revise(old)
        #expect(computer.sent.isEmpty)
        #expect(controls.feedback == "Less.")
    }

    @Test func aPlanThatIsTooLongGetsOnlyFeedback() async throws {
        computer.current.plan = ComputerProposedPlan(id: "p1", markdown: "# Plan\n\n[…]", isComplete: false)
        await controls.load()
        #expect(controls.approveBlock(try plan) == .planTooLong && controls.planBlock == nil)
        await controls.approve(try plan, mode: .supervised)
        #expect(controls.problem == .planTooLong)
        #expect(computer.sent.isEmpty && faceID.asked.isEmpty)
        controls.feedback = "Make it shorter."
        await controls.revise(try plan)
        #expect(computer.sent == [.revise("p1", "Make it shorter.")])
    }

    @Test func aPickedModeDoesNotGoToTheNextPlan() async {
        await controls.load()
        controls.planMode = .auto
        computer.current.plan = ComputerProposedPlan(id: "p2", markdown: "# Other plan")
        await controls.load()
        #expect(controls.planMode == .supervised)
    }

    @Test func anAnsweredPlanGetsNoSecondAnswer() async throws {
        await controls.load()
        let answered = try plan
        computer.states.isOn = true
        let approving = Task { await controls.approve(answered, mode: .auto) }
        await computer.states.waitFor()
        // The new state is not here yet.
        await controls.approve(answered, mode: .auto)
        #expect(controls.problem == .oldPlan)
        computer.states.release()
        await approving.value
        #expect(computer.sent.count == 1)
    }

    @Test func aRefusedOldPlanKeepsItsReason() async throws {
        await controls.load()
        computer.commandError = ComputerControlsError.refused("old_plan")
        computer.current.plan = nil
        await controls.approve(try plan, mode: .auto)
        #expect(controls.state?.plan == nil && controls.problem == .oldPlan)
    }

    @Test func feedbackStaysUntilTheComputerHasIt() async throws {
        await controls.load()
        controls.feedback = "  \n"
        #expect(!controls.canRevise)
        controls.feedback = " Use less code. "
        computer.commandError = ComputerControlsError.notSent
        await controls.revise(try plan)
        #expect(controls.problem == .notSent && controls.feedback == " Use less code. ")
        await controls.revise(try plan)
        #expect(computer.sent.last == .revise("p1", "Use less code."))
        #expect(faceID.asked == [.openKey, .openKey])
        #expect(controls.feedback.isEmpty && controls.state?.settings.isPlanning == true)
    }

    @Test func aNewTextDuringTheSendStays() async throws {
        await controls.load()
        controls.feedback = "First"
        computer.commands.isOn = true
        let current = try plan
        let revising = Task { await controls.revise(current) }
        await computer.commands.waitFor()
        controls.feedback = "Second"
        computer.commands.release()
        await revising.value
        #expect(controls.feedback == "Second")
    }

    @Test func feedbackInAWiderModeAsksAgain() async throws {
        computer.current.settings.mode = .auto
        await controls.load()
        controls.feedback = "Less."
        await controls.revise(try plan)
        #expect(faceID.asked == [.askAgain])
    }

    @Test func withNoConsentThePlanIsClosedButTheModeIsNot() async throws {
        computer.current.settings.mode = .auto
        await controls.load()
        computer.access?.hasConsent = false
        #expect(controls.planBlock == .noConsent)
        await controls.approve(try plan, mode: .supervised)
        #expect(controls.problem == .noConsent && computer.sent.isEmpty)
        await controls.change(.mode(.supervised))
        #expect(computer.sent == [.change(.mode(.supervised))])
    }

    // MARK: Texts

    @Test func eachTextIsInTheCatalog() throws {
        let file = URL(filePath: #filePath).resolvingSymlinksInPath().deletingLastPathComponent()
            .appending(path: "../../../i18n/locales/ui/en.json")
        let catalog = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: file)) as? [String: Any])
        var keys = ComputerControlsProblem.allCases.map(\.textKey)
        keys += ComputerChatMode.allCases.flatMap { [$0.textKey, $0.controlsEffectKey] }
        keys += ["none", "minimal", "low", "medium", "high", "xhigh", "max"].compactMap(ComputerControlEffort.textKey)
        for kind in ComputerChatApproval.Kind.allCases {
            for reach in [ComputerChatApproval.Reach.action, .kind] {
                let request = ComputerChatApproval(
                    id: "c", turnID: "t", kind: kind, tool: "", command: "", folder: "", sessionReach: reach)
                keys.append(try #require(request.reachKey))
            }
        }
        #expect(ComputerControlEffort.textKey("warp") == nil)
        #expect(keys.filter { catalog[$0] == nil } == [])
    }
}
