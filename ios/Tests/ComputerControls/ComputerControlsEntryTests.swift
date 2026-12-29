import Foundation
import Testing

@testable import Skynet
@testable import SkynetCore

@MainActor
@Suite struct ComputerControlsEntryTests {
    private let world = World()
    private let relay = ControlsRelay()
    private let panels: ComputerPanels
    private let request = ComputerChatApproval.sample()

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true))
        allow([.controls])
        panels.update(connection: .connected)
        panels.update(status: ComputerChatStatus(mode: .supervised, turnID: "t1", approvals: [request]))
    }

    private func allow(_ groups: Set<ComputerCommandGroup>, session: Bool = true) {
        panels.update(
            policy: ComputerPolicy(
                highestMode: .auto, supportedGroups: groups, allowedGroups: groups, allowsSessionApproval: session))
    }

    private func entry() throws -> ComputerControlsEntry {
        try #require(panels.entry(.controls) as? ComputerControlsEntry)
    }

    @Test func theLimitsAndTheConnectionAreReal() async throws {
        let controls = try entry().controls
        #expect(!controls.isAboveLimit(.auto) && controls.isAboveLimit(.fullAccess))
        relay.error = .offline
        await controls.load()
        #expect(controls.block == .oldState && controls.state == nil)
        relay.error = nil
        await controls.load()
        #expect(controls.block == nil)
        panels.update(connection: .connecting)
        #expect(controls.block == .offline)
        allow([.chats])
        #expect(controls.block == .notAllowed)
        #expect(world.key.questions == 0)
    }

    @Test func theAnswerOfTheComputerShows() async throws {
        let controls = try entry().controls
        await controls.load()
        let state = try #require(controls.state)
        #expect(
            state.settings
                == ComputerControlSettings(
                    model: "big", effort: "high", isFast: false, mode: .supervised, isPlanning: true))
        // The phone leaves out a mode that it cannot explain.
        #expect(
            state.models == [
                ComputerControlModel(
                    id: "big", name: "Big", efforts: ["low", "high"], hasFastAnswers: true, modes: [.supervised, .auto],
                    hasPlanMode: true)
            ])
        #expect(state.plan == ComputerProposedPlan(id: "p9", turnID: "t9", markdown: "# Plan"))
        #expect(state.runningMode == .supervised)
        panels.update(status: ComputerChatStatus(mode: .supervised))
        await controls.load()
        #expect(controls.state?.runningMode == nil)
    }

    @Test func aPlanThatThePhoneGetsInPartIsNotComplete() async throws {
        relay.controls = relay.controls.replacing(#""complete":true"#, with: #""complete":false"#)
        let controls = try entry().controls
        await controls.load()
        #expect(controls.approveBlock(try #require(controls.state?.plan)) == .planTooLong)
    }

    @Test func aBadAnswerOfTheComputerShowsNoControls() async throws {
        relay.error = ControlsRelay.badAnswer
        let controls = try entry().controls
        await controls.load()
        #expect(controls.state == nil && controls.block == .oldState)
    }

    @Test(arguments: [
        #"{"permission_mode":"mode_of_a_new_version","plan_mode":true,"fast":false,"models":[]}"#, "{}",
    ])
    func anAnswerThatThePhoneCannotReadShowsNoControls(answer: String) async throws {
        relay.controls = answer
        let controls = try entry().controls
        await controls.load()
        #expect(controls.state == nil && controls.block == .oldState)
    }

    @Test(arguments: [
        (ComputerControlChange.model("small"), RemoteCommandType.controlsModel, #"{"model":"small"}"#),
        (.effort("low"), .controlsEffort, #"{"effort":"low"}"#), (.effort(nil), .controlsEffort, "{}"),
        (.fastAnswers(true), .controlsFast, #"{"fast":true}"#),
        (.mode(.auto), .controlsPermissionMode, #"{"permission_mode":"auto"}"#),
        (.planMode(false), .controlsPlanMode, #"{"plan_mode":false}"#),
    ])
    func eachChangeIsOneCommand(change: ComputerControlChange, type: RemoteCommandType, body: String) async throws {
        let link = try entry().link
        _ = try await link.state()
        let settings = try await link.change(change)
        #expect(relay.sent.map(\.type) == [.controlsRead, type])
        #expect(relay.sent.last.map { ($0.chatID, String(decoding: $0.body, as: UTF8.self)) } ?? ("", "") == ("chat", body))
        switch change {
        case .model(let id): #expect(settings.model == id)
        case .effort(let level): #expect(settings.effort == level)
        case .fastAnswers(let isOn): #expect(settings.isFast == isOn)
        case .mode(let mode): #expect(settings.mode == mode)
        case .planMode(let isOn): #expect(settings.isPlanning == isOn)
        }
    }

    @Test func aPlanAnswerNamesTheTurnAndThePlan() async throws {
        let link = try entry().link
        let plan = try #require(try await link.state().plan)
        let approved = try await link.approve(plan, mode: .auto)
        #expect(approved.mode == .auto && !approved.isPlanning)
        _ = try await link.revise(plan, feedback: "Add tests")
        let answers = relay.sent.dropFirst()
        #expect(answers.allSatisfy { $0.type == .controlsAnswerPlan && $0.chatID == "chat" && $0.turnID == "t9" })
        #expect(
            try answers.map { try JSONDecoder().decode([String: String].self, from: $0.body) } == [
                ["plan_id": "p9", "decision": "approve", "permission_mode": "auto"],
                ["plan_id": "p9", "decision": "feedback", "text": "Add tests"],
            ])
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "failed", reason: "old_plan"), ComputerControlsProblem.oldPlan),
        (.refused(code: "failed", reason: "plan_too_long"), .planTooLong), (ControlsRelay.badAnswer, .other),
        (.refused(code: "not_allowed", reason: "session_off"), .sessionOff),
        (.refused(code: "not_allowed", reason: ""), .notAllowed),
        (.refused(code: "request_changed", reason: ""), .changed),
        (.refused(code: "result_unknown", reason: ""), .answerLost), (.answerLost, .answerLost),
        (.sessionEnded, .answerLost), (.noConsent, .noConsent), (.offline, .notSent), (.locked, .notSent),
    ])
    func eachRefusalHasItsText(failure: RelayFailure, problem: ComputerControlsProblem) async throws {
        relay.error = failure
        do {
            _ = try await entry().link.change(.planMode(true))
            Issue.record("The change worked")
        } catch {
            #expect(ComputerControlsProblem(error) == problem)
        }
    }

    @Test func theSessionAnswerCarriesTheHashOfTheRequest() async throws {
        let allowance = try entry().allowance
        allowance.ask(request)
        await allowance.confirm(request)
        let command = try #require(relay.sent.last)
        #expect(command.type == .controlsApproveSession && (command.turnID, command.callID) == ("t1", "c1"))
        #expect(String(decoding: command.body, as: UTF8.self).contains(try #require(request.request).hash))
        #expect(allowance.failure == nil && panels.context.answeredHere == [request.id])
    }

    @Test func theSessionIsOfferedOnlyForTheRequestThatWaits() throws {
        let allowance = try entry().allowance
        #expect(allowance.isOffered(request))
        #expect(!allowance.isOffered(.sample(text: "make deploy")))
        panels.context.answeredHere = [request.id]
        #expect(!allowance.isOffered(request))
        panels.context.answeredHere = []
        panels.update(hasConsent: false)
        #expect(!allowance.isOffered(request))
        panels.update(hasConsent: true)
        allow([.controls], session: false)
        #expect(!allowance.isOffered(request))
    }

    @Test func aFailedAnswerLeavesTheRequestOpen() async throws {
        let allowance = try entry().allowance
        relay.error = .unreachable
        try await world.unlock.unlock(World.studio.id)
        allowance.ask(request)
        await allowance.confirm(request)
        // Face ID each time, also while the key is open.
        #expect(world.key.questions == 2)
        #expect(allowance.failure?.problem == .notSent)
        #expect(panels.context.answeredHere.isEmpty && allowance.isOffered(request))
    }

    @Test(arguments: [(UnlockFailure.cancelled, ComputerControlsProblem.notConfirmed), (.noPasscode, .noPasscode)])
    func noFaceIDSendsNothing(reason: UnlockFailure, problem: ComputerControlsProblem) async throws {
        let allowance = try entry().allowance
        world.key.error = reason
        allowance.ask(request)
        await allowance.confirm(request)
        #expect(allowance.failure?.problem == problem && panels.context.answeredHere.isEmpty)
    }

    @Test func anAnswerDuringFaceIDStopsTheAllowance() async throws {
        let allowance = try entry().allowance
        world.key.during = { [context = panels.context, request] in context.answeredHere.insert(request.id) }
        allowance.ask(request)
        await allowance.confirm(request)
        #expect(allowance.failure?.problem == .notWaiting)
        // The answer of the chat stays.
        #expect(panels.context.answeredHere == [request.id])
    }

    @Test func thePlanShowsEachLineWithItsMarks() {
        #expect(
            ComputerProposedPlan.shown("# תוכנית\r\n\tstep\u{202E}")
                == "\u{2068}# תוכנית\u{2069}\n\u{2068}    step⟨U+202E⟩\u{2069}")
    }
}
