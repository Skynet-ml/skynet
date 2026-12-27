import Foundation
import Testing

@testable import SkynetCore

@MainActor
final class FakeSetupChat: RunSetupChat {
    private(set) var briefs: [RunSetupBrief] = []
    private(set) var leaves = 0
    var answer: @MainActor (RunSetupBrief) async -> String? = { _ in "chat-1" }

    func begin(_ brief: RunSetupBrief) async -> String? {
        briefs.append(brief)
        return await answer(brief)
    }

    func leave() { leaves += 1 }
}

@MainActor
struct RunSetupFlowTests {
    let server = FakeSetupServer()
    let clock = SetupClock()
    let chat = FakeSetupChat()
    let sheet = FakeSheet()

    private func flow(conversationID: String? = nil, pendingStart: RunSetupPendingStart? = nil) -> RunSetupFlow {
        RunSetupFlow(
            gitHub: GitHubConnectModel(
                connection: server, callback: GitHubCallback(urlScheme: "skynet-ios")!, sheet: sheet),
            picker: RepositoryPickerModel(connection: server, pace: clock.pace), chat: chat,
            conversationID: conversationID
        ) { [server, clock] id in
            RunSetupReviewModel(
                conversationID: id, connection: server, writer: "phone-1", pendingStart: pendingStart,
                pace: clock.pace)
        }
    }

    private func pick(_ flow: RunSetupFlow, _ index: Int = 0) async {
        await flow.picker.load()
        await flow.picker.choose(flow.picker.state.repositories[index])
        flow.confirmRepository()
    }

    /// Goes to the goal step with a chat.
    private func atGoal() async -> RunSetupFlow {
        let flow = flow()
        await flow.begin()
        await pick(flow)
        flow.setGoal("Faster", measure: "Time of the test")
        await flow.sendGoal()
        return flow
    }

    private func atReview() async -> RunSetupFlow {
        let flow = await atGoal()
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        return flow
    }

    @Test func aPersonGoesFromTheSignInToARun() async {
        server.isGitHubConnected = false
        sheet.answer = { _ in URL(string: "skynet-ios://connectors/callback?state=state-1&code=abc") }
        let flow = flow()
        await flow.begin()
        #expect(flow.state.step == .connect)
        await flow.gitHub.signIn()
        #expect(flow.state.step == .repository)
        await pick(flow)
        #expect(flow.state.step == .goal)
        #expect(!flow.state.canSendGoal)
        flow.setGoal("Faster", measure: " ")
        #expect(!flow.state.canSendGoal)
        flow.setGoal("Faster", measure: "Time of the test")
        await flow.sendGoal()
        #expect(chat.briefs.map(\.pick) == [.init(repository: "octo/parser", branch: "main")])
        flow.openReview()
        #expect(flow.state.step == .review)
        flow.goToStart()
        #expect(flow.state.step == .review)
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        flow.goToStart()
        #expect(flow.state.step == .start)
        #expect(flow.review?.state.limitCents == 300)
        await flow.review?.start()
        #expect(flow.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
    }

    @Test func aGoalWithNoAnswerStaysWithTheChat() async {
        chat.answer = { _ in nil }
        let flow = await atGoal()
        #expect(flow.state.hasChat)
        #expect(flow.state.conversationID == nil)
        // Only the chat sends again, so the form is closed and there is no review yet.
        #expect(!flow.state.canSendGoal)
        await flow.sendGoal()
        flow.openReview()
        #expect(flow.state.step == .goal)
        flow.back()
        flow.confirmRepository()
        #expect(flow.state.hasChat && chat.leaves == 0)

        flow.chatBegan("chat-1")
        flow.chatBegan("chat-2")
        #expect(flow.state.conversationID == "chat-1")
        #expect(chat.briefs.count == 1)
        flow.openReview()
        #expect(flow.state.step == .review)
    }

    @Test func aChatOfNoSetupIsNotTaken() {
        let flow = flow()
        flow.chatBegan("chat-1")
        #expect(flow.state.conversationID == nil)
    }

    @Test func anotherRepositoryGetsItsOwnChat() async {
        let flow = await atGoal()
        flow.back()
        flow.confirmRepository()
        #expect(flow.state.conversationID == "chat-1")
        flow.back()
        await pick(flow, 1)
        #expect(flow.state.conversationID == nil)
        #expect(flow.state.canSendGoal)
        #expect(chat.leaves == 1)
        await flow.sendGoal()
        #expect(chat.briefs.map(\.pick.repository) == ["octo/parser", "octo/site"])
    }

    @Test func aLateChatOfTheOldRepositoryIsDropped() async {
        let gate = SetupGate()
        chat.answer = { brief in
            guard brief.pick.repository == "octo/parser" else { return "chat-new" }
            await gate.pass()
            return "chat-old"
        }
        let flow = flow()
        await flow.begin()
        await pick(flow)
        flow.setGoal("Faster", measure: "Time")
        let old = Task { await flow.sendGoal() }
        await setupEventually("the first goal is on its way") { gate.isReached }
        flow.back()
        await pick(flow, 1)
        await flow.sendGoal()
        gate.open()
        await old.value
        #expect(flow.state.conversationID == "chat-new")
    }

    @Test func aChangeGoesBackToTheChatAndEndsTheLease() async {
        let flow = await atReview()
        flow.askForChange()
        #expect(flow.state.step == .goal)
        #expect(flow.review?.state.lease == .unknown)
        server.revision = 4
        flow.openReview()
        await setupEventually("the new review") { flow.review?.state.review?.revision == 4 }
    }

    @Test func aRefusedStartGoesBackToTheReview() async {
        let flow = await atReview()
        flow.goToStart()
        server.revision = 9
        await flow.review?.start()
        #expect(flow.state.step == .review)
        #expect(flow.review?.state.notice == .setupChanged)
        #expect(flow.state.startedRunID == nil)
    }

    @Test func anOpenStartStaysOnItsScreen() async {
        let flow = await atReview()
        flow.goToStart()
        server.losesReply = { $0.target.contains("/submit") }
        await flow.review?.start()
        #expect(!flow.canGoBack)
        flow.back()
        flow.askForChange()
        #expect(flow.state.step == .start)
        flow.enterBackground()
        await flow.enterForeground()
        server.losesReply = { _ in false }
        await flow.review?.start()
        #expect(flow.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
    }

    @Test func aStartFromTheDiskOpensAtTheStart() async {
        let pending = RunSetupPendingStart(
            key: "old", conversationID: "chat-1", writer: "phone-1", revision: 3, limitCents: 200, payments: [],
            secretIDs: [])
        let flow = flow(conversationID: "chat-1", pendingStart: pending)
        await flow.begin()
        #expect(flow.state.step == .start)
        await flow.review?.start()
        #expect(flow.state.startedRunID == "run-1")
        #expect(server.submits.map(\.idempotencyKey) == ["old"])
    }

    @Test func theViewHearsOfAReviewBeforeItOpens() async {
        let flow = await atGoal()
        var phases: [RunSetupReviewModel.Phase] = []
        flow.onChange = { _ in
            guard let review = flow.review, review.onChange == nil else { return }
            review.onChange = { phases.append($0.phase) }
        }
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        #expect(phases.first == .loading)
        #expect(phases.last == .ready)
        flow.goToStart()
        flow.back()
        #expect(flow.state.step == .review)
    }

    @Test func aCopyBeginsAtTheReview() async {
        let flow = flow(conversationID: "chat-1")
        await flow.begin()
        #expect(flow.state.step == .review)
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
    }

    @Test func aLostGitHubLinkComesBackToTheSameStep() async {
        let flow = await atReview()
        flow.goToStart()
        server.intercept = { $0.target.contains("/submit") ? .error(409, "connectors.expired") : nil }
        await flow.review?.start()
        #expect(flow.state.step == .connect)
        #expect(flow.gitHub.state.isExpired)
        server.intercept = { _ in nil }
        sheet.answer = { _ in URL(string: "skynet-ios://connectors/callback?state=state-1&code=abc") }
        await flow.gitHub.signIn()
        #expect(flow.state.step == .review)
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
    }

    @Test func aConnectionMadeInTheBrowserIsFoundOnReturn() async {
        server.isGitHubConnected = false
        let flow = flow()
        await flow.begin()
        #expect(flow.state.step == .connect)
        flow.enterBackground()
        server.isGitHubConnected = true
        await flow.enterForeground()
        #expect(flow.state.step == .repository)
    }
}
