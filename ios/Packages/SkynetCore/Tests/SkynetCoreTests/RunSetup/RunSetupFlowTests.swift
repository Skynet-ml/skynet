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
    let store = RunSetupStore(defaults: UserDefaults(suiteName: UUID().uuidString)!, account: "dana")

    private func flow(conversationID: String? = nil, opensChat: Bool = false, pendingStart: RunSetupPendingStart? = nil) -> RunSetupFlow {
        RunSetupFlow(
            gitHub: GitHubConnectModel(
                connection: server, callback: GitHubCallback(urlScheme: "skynet-ios")!, sheet: sheet),
            picker: RepositoryPickerModel(connection: server, pace: clock.pace), chat: chat,
            connection: server, store: store, conversationID: conversationID, opensChat: opensChat
        ) { [server, clock, store] id, pick in
            RunSetupReviewModel(
                conversationID: id, connection: server, writer: "phone-1", store: store, pick: pick,
                pendingStart: pendingStart, pace: clock.pace)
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
        flow.chatChanged(Self.chat())
        return flow
    }

    /// The chat with the agent's work, or with nothing that runs.
    private static func chat(isWorking: Bool = false, _ call: ChatToolCall? = nil) -> ChatModel.State {
        var state = ChatModel.State()
        (state.phase, state.conversationID, state.isWorking) = (.ready, "chat-1", isWorking)
        if let call {
            let row = ChatToolRow(call: call, awaitsApproval: false, children: [])
            let work = ChatWork(items: [.tool(row)], isRunning: isWorking, seconds: nil)
            state.turnRows = [ChatRow(id: "work", content: .work(work))]
        }
        return state
    }

    private func atReview() async -> RunSetupFlow {
        let flow = await atGoal()
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        return flow
    }

    @Test func theReviewWaitsForTheEndOfTheTurn() async {
        let flow = await atGoal()
        flow.chatChanged(Self.chat(isWorking: true))
        flow.openReview()
        #expect(flow.state.step == .goal)
        var lost = Self.chat()
        lost.turnRows = [ChatRow(id: "end", content: .ending(.lost))]
        flow.chatChanged(lost)
        #expect(!flow.state.canOpenReview)

        server.agentWrites(engine: "gepa")
        server.holder = nil
        flow.chatChanged(Self.chat(isWorking: false, Self.call(["revision": 4, "fields": ["optimizer_choice"]])))
        #expect(flow.state.turn?.notes == [])
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        #expect(flow.review?.state.review?.engine == "gepa")
        // The server saved it. The phone sends no copy.
        #expect(server.sent("PUT /wizard/setup-draft").isEmpty)
    }

    private static func call(_ answer: [String: Any], id: String = "call-1") -> ChatToolCall {
        let data = try! JSONSerialization.data(withJSONObject: ["setup_draft": answer, "wizard_state": [String: Any]()])
        var call = ChatToolCall(id: id, tool: "update_wizard_state", status: .done)
        call.result = try! JSONDecoder().decode(ChatJSON.self, from: data)
        return call
    }

    /// Unsaved changes do not close the review.
    @Test func eachFieldThatIsNotSavedHasAReason() async {
        let flow = await atGoal()
        func notes(_ answer: [String: Any]) -> [RunSetupText]? {
            flow.chatChanged(Self.chat(Self.call(answer)))
            #expect(flow.state.canOpenReview)
            return flow.state.turn?.notes
        }
        func text(_ name: String) -> RunSetupText { RunSetupText(name) }
        #expect(
            notes(["revision": 4, "fields": ["job_name"], "skipped": ["staged_dataset_id", "input_fields", "run_code"]])
                == [text("save.left_out"), text("review.inputs"), text("computer.other")])
        let refusals = [
            ("locked", "save.locked"), ("submitting", "save.ended"), ("deleted", "save.ended"),
            ("refused", "save.failed"), ("failed", "save.failed"), ("newer", "save.failed"),
        ]
        for (reason, name) in refusals {
            let skipped = ["task_objective", "repo_branch", "max_cost_cents", "model_config"]
            #expect(
                notes(["revision": 0, "fields": [String](), "skipped": skipped, "reason": reason, "note": "Tell"])
                    == [name, "goal.title", "repository.title", "review.limit", "review.model"].map(text))
        }
        let full: [String: Any] = [
            "revision": 4, "fields": [String](), "skipped": ["metric_code"], "reason": "refused",
            "code": "user.storage.quota_exceeded",
        ]
        #expect(notes(full) == [text("problem.storage"), text("save.failed"), text("review.metric")])
    }

    @Test func aLaterSaveAndTheNextTurnEndTheNote() async {
        let flow = await atGoal()
        let failed = Self.call(["revision": 0, "fields": [String](), "skipped": ["job_name"], "reason": "failed"])
        var chat = Self.chat(failed)
        flow.chatChanged(chat)
        #expect(flow.state.turn?.unsaved.count == 1)
        var steer = ChatMessage(role: .user, text: "And faster")
        steer.isSteer = true
        chat.turnRows.append(ChatRow(id: "steer", content: .user(steer)))
        flow.chatChanged(chat)
        #expect(flow.state.turn?.unsaved.count == 1)
        // A script writes the field again.
        let child = ChatToolRow(
            call: Self.call(["revision": 5, "fields": ["job_name"]], id: "call-2"), awaitsApproval: false, children: [])
        let script = ChatToolRow(
            call: ChatToolCall(id: "script", tool: "run", status: .done), awaitsApproval: false, children: [child])
        var saved = chat
        saved.turnRows.append(
            ChatRow(id: "more", content: .work(ChatWork(items: [.tool(script)], isRunning: false, seconds: nil))))
        flow.chatChanged(saved)
        #expect(flow.state.turn?.unsaved == [])
        chat.turnRows.append(ChatRow(id: "next", content: .user(ChatMessage(role: .user, text: "Go on"))))
        flow.chatChanged(chat)
        #expect(flow.state.turn?.unsaved == [])
    }

    // MARK: The repository of a new setup

    /// The agent knows the repository from the chat, so it writes only the other parts.
    @Test(arguments: [false, true]) func theReviewPutsThePickedRepositoryIntoTheSetup(appRestarts: Bool) async throws {
        (server.hasSetup, server.repository, server.revision) = (false, "", 0)
        var flow = await atGoal()
        #expect(try await flow.agentFields(Self.chat())?["repository"] == .string("octo/parser"))
        server.agentWrites(engine: "gepa")
        server.holder = nil
        if appRestarts {
            flow = self.flow(conversationID: "chat-1", opensChat: true)
            await flow.begin()
            flow.chatChanged(Self.chat())
        }
        #expect(try await flow.agentFields(Self.chat())?["repository"] == .string("octo/parser"))
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        #expect(flow.review?.state.review?.repository == "octo/parser")
        #expect(server.engine == "gepa")
        #expect(server.sent("PUT /wizard/setup-draft").count == 1)
    }

    @Test func aRepositoryOfTheAgentOrOfAnotherDeviceStays() async {
        let flow = await atGoal()
        server.repository = "octo/site"
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        #expect(flow.review?.state.review?.repository == "octo/site")
        #expect(server.sent("PUT /wizard/setup-draft").isEmpty)
    }

    @Test func aRepositoryThatWouldEraseATypedSecretStaysOut() async {
        let flow = await atGoal()
        (server.repository, server.typedSecrets) = ("", ["TOKEN"])
        flow.openReview()
        await setupEventually("the review loads") { flow.review?.state.phase == .ready }
        #expect(flow.review?.state.missing == [.missing(.repository)])
        #expect(server.typedSecrets == ["TOKEN"])
    }

    @Test func aChatWithAStartedRunSendsNoSetup() async throws {
        let flow = await atGoal()
        #expect(store.openSetup?.conversationID == "chat-1")
        server.hasSetup = false
        #expect(try await flow.agentFields(Self.chat()) == nil)
        #expect(store.openSetup == nil)
    }

    @Test func theFirstMessageNamesThePickedRepository() async throws {
        let flow = flow()
        await flow.begin()
        await pick(flow)
        let fields = try #require(try await flow.agentFields(ChatModel.State()))
        #expect(fields["repository"] == .string("octo/parser"))
        #expect(fields["repo_branch"] == .string("main"))
        #expect(fields["data_mode"] == .string("single"))
        #expect(!server.log.contains { $0.contains("setup-draft") })
    }

    @Test func aMessageOfAChatWithNoAnswerSaysWhy() async throws {
        let flow = await atGoal()
        server.isOnline = false
        await #expect(throws: ChatFailure.unreachable) { try await flow.agentFields(Self.chat()) }
        server.isOnline = true
        #expect(try await flow.agentFields(Self.chat())?["optimizer_choice"] == .string("auto"))
    }

    /// The metric is in the repository, so the server cannot read it without the connection.
    @Test func anExpiredConnectionThatHidesTheMetricGoesBackToGitHub() async {
        let flow = await atGoal()
        server.hasDraftMetric = false
        server.repositoryError = "connectors.expired"
        flow.openReview()
        await setupEventually("the flow asks for GitHub") { flow.state.step == .connect }
    }

    /// The person can disconnect GitHub on another device after the start.
    @Test func anOpenStartNeedsNoGitHub() async {
        server.isGitHubConnected = false
        let pending = RunSetupPendingStart(
            key: "key-1", conversationID: "chat-1", writer: "phone-1", revision: 3, limitCents: 300,
            payments: [.init(role: "reflection_model", name: "openai/gpt-mini", payment: .credit)], secretIDs: [])
        let flow = flow(conversationID: "chat-1", pendingStart: pending)
        await flow.enterForeground()
        #expect(flow.state.step == .start)
        #expect(!server.log.contains("GET /connectors"))
        await flow.review?.start()
        #expect(flow.state.startedRunID == "run-1")
    }

    @Test func aSetupWithNoOpenStartStillNeedsGitHub() async {
        server.isGitHubConnected = false
        let flow = flow(conversationID: "chat-1")
        await flow.enterForeground()
        #expect(flow.state.step == .connect)
        server.isGitHubConnected = true
        await flow.enterForeground()
        #expect(flow.state.step == .review)
    }

    @Test func aSetupThatIsNotReadyOpensAtItsChat() async {
        let flow = flow(conversationID: "chat-1", opensChat: true)
        await flow.begin()
        #expect(flow.state.step == .goal)
        #expect(flow.state.hasChat)
        // The chat did not load yet, so it can hold a change that is not saved.
        #expect(!flow.state.canOpenReview)
        flow.chatChanged(Self.chat())
        #expect(flow.state.canOpenReview)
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
        flow.chatChanged(Self.chat())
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
        flow.chatChanged(Self.chat())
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
