import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerControlsEntryTests {
    private let world = World()
    private let panels: ComputerPanels
    private let request = ComputerChatApproval.sample()

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: NoRelay(), unlock: world.unlock, hasConsent: true))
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
        await controls.load()
        #expect(!controls.isAboveLimit(.auto) && controls.isAboveLimit(.fullAccess))
        // The real commands wait for SKY-1733.
        #expect(controls.block == .oldState && controls.state == nil)
        panels.update(connection: .connecting)
        #expect(controls.block == .offline)
        allow([.chats])
        #expect(controls.block == .notAllowed)
        #expect(world.key.questions == 0)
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
