import Foundation
import Testing

@testable import SkynetCore

/// The person allows the work of the AI before the run setup sends the first request that starts it.
@MainActor
struct RunSetupConsentTests {
    /// Stands in for the consent sheet.
    @MainActor
    private final class Person {
        /// The next answers; after them, "Allow".
        var answers: [Bool] = []
        /// One for each question: whether the server refused before it.
        private(set) var asked: [Bool] = []
        var beforeAnswer: @MainActor () async -> Void = {}

        func ask(_ wasRefused: Bool) async -> Bool {
            asked.append(wasRefused)
            await beforeAnswer()
            return answers.isEmpty ? true : answers.removeFirst()
        }
    }

    private static let missing = RunSetupResponse.error(403, "ai_consent.required")

    private let server = FakeSetupServer()
    private let clock = SetupClock()
    private let person = Person()
    private let chat = FakeSetupChat()
    private let store = RunSetupStore(defaults: UserDefaults(suiteName: UUID().uuidString)!, account: "dana")

    private var keys: [String?] { server.submits.map(\.idempotencyKey) }

    private func review() async -> RunSetupReviewModel {
        let model = RunSetupReviewModel(
            conversationID: "chat-1", connection: server, writer: "phone-1", store: store, pace: clock.pace)
        model.requireConsent = { [person] in await person.ask($0) }
        model.open()
        await setupEventually("the review is ready") { model.state.canStart && clock.isWaiting }
        return model
    }

    /// The server refuses the first calls to this route, and then works.
    private func refuse(_ route: String, times: Int = 1) {
        var left = times
        server.intercept = {
            guard $0.target.contains(route), left > 0 else { return nil }
            left -= 1
            return Self.missing
        }
    }

    // MARK: Start

    @Test func aStartAsksFirstAndGoesOutAfterYes() async {
        let model = await review()
        person.beforeAnswer = { [server] in
            #expect(server.submits.isEmpty)
            #expect(model.state.pendingStart == nil)
        }
        await model.start()
        #expect(person.asked == [false])
        #expect(model.state.startedRunID == "run-1")
        #expect(server.submits.count == 1)
    }

    @Test func aStartThatThePersonDoesNotAllowChangesNothing() async {
        let model = await review()
        model.setLimit(cents: 100)
        await setupEventually("the limit is saved") { model.state.canStart }
        let before = model.state
        person.answers = [false]
        await model.start()
        #expect(server.submits.isEmpty)
        #expect(model.state == before)
        await model.start()
        #expect(model.state.startedRunID == "run-1")
    }

    @Test func aSecondSlideDuringTheQuestionDoesNothing() async {
        let model = await review()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        let first = Task { await model.start() }
        await setupEventually("the question shows") { gate.isReached }
        #expect(!model.state.canStart)
        #expect(!model.state.canChange)
        await model.start()
        gate.open()
        await first.value
        #expect(person.asked == [false])
        #expect(server.submits.count == 1)
    }

    @Test func aSetupThatChangesDuringTheQuestionDoesNotStart() async {
        let model = await review()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        let start = Task { await model.start() }
        await setupEventually("the question shows") { gate.isReached }
        let old = model.state.review
        server.holder = "web"
        clock.wake()
        await setupEventually("another device has the setup") { model.state.lease != .held && clock.isWaiting }
        server.agentWrites(engine: "gepa")
        server.holder = nil
        clock.wake()
        await setupEventually("the review is new") { model.state.review != old && clock.isWaiting }
        gate.open()
        await start.value
        #expect(server.submits.isEmpty)
        #expect(model.state.notice == .setupChanged)
        #expect(model.state.pendingStart == nil)
    }

    @Test func aStartThatTheServerRefusesAsksAgainAndRepeatsOnce() async {
        let model = await review()
        refuse("/submit")
        await model.start()
        #expect(person.asked == [false, true])
        #expect(model.state.startedRunID == "run-1")
        // The same start: a new key could make a second run.
        #expect(keys.count == 2 && Set(keys).count == 1)
    }

    @Test func aStartThatTheServerRefusesTwiceStops() async {
        let model = await review()
        refuse("/submit", times: 9)
        await model.start()
        #expect(person.asked == [false, true])
        #expect(server.submits.count == 2)
        #expect(model.state.notice == .problem(.consentNeeded))
        #expect(model.state.pendingStart == nil)
    }

    @Test func aRefusedStartThatThePersonDoesNotAllowEnds() async {
        let starts = RunSetupStarts(store: store)
        let model = await review()
        model.follow(by: starts) { _ in }
        refuse("/submit")
        person.answers = [true, false]
        await model.start()
        #expect(server.submits.count == 1)
        #expect(server.runs.isEmpty)
        #expect(model.state.pendingStart == nil)
        #expect(model.state.notice == .problem(.consentNeeded))
        #expect(store.pendingStarts.isEmpty)
        // Without a reason, the banner would show for ever that the start is on its way.
        #expect(starts.shown?.status == .refused(.consentNeeded))
        await model.start()
        #expect(model.state.startedRunID == "run-1")
    }

    /// Its run can exist, so a "Not now" must not end it.
    @Test(arguments: [[false], [true, false]])
    func anOpenStartStaysOpenAfterNotNow(answers: [Bool]) async {
        let model = await review()
        server.losesReply = { $0.target.contains("/submit") }
        await model.start()
        #expect(model.state.notice == .startUnconfirmed)
        let open = model.state.pendingStart
        server.losesReply = { _ in false }
        refuse("/submit")
        person.answers = answers
        await model.start()
        #expect(open != nil)
        #expect(model.state.pendingStart == open)
        #expect(model.state.notice == .startUnconfirmed)
        server.intercept = { _ in nil }
        await model.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(server.runs.count == 1)
        #expect(Set(keys).count == 1)
    }

    // MARK: Goal

    private func goal() async -> RunSetupFlow {
        let flow = RunSetupFlow(
            gitHub: GitHubConnectModel(
                connection: server, callback: GitHubCallback(urlScheme: "skynet-ios")!, sheet: FakeSheet()),
            picker: RepositoryPickerModel(connection: server, pace: clock.pace), chat: chat,
            connection: server, store: store
        ) { [server, clock, store] id, pick in
            RunSetupReviewModel(
                conversationID: id, connection: server, writer: "phone-1", store: store, pick: pick,
                pace: clock.pace)
        }
        flow.requireConsent = { [person] in await person.ask($0) }
        await flow.begin()
        await pick(flow, 0)
        flow.setGoal("Faster", measure: "Time of the test")
        return flow
    }

    private func pick(_ flow: RunSetupFlow, _ index: Int) async {
        await flow.picker.load()
        await flow.picker.choose(flow.picker.state.repositories[index])
        flow.confirmRepository()
    }

    @Test func aGoalThatThePersonDoesNotAllowStaysInTheForm() async {
        let flow = await goal()
        person.answers = [false]
        await flow.sendGoal()
        #expect(person.asked == [false])
        #expect(chat.briefs.isEmpty)
        #expect(!flow.state.hasChat)
        #expect(flow.state.step == .goal)
        #expect(flow.state.goal == "Faster")
        #expect(flow.state.measure == "Time of the test")
        #expect(flow.state.canSendGoal)
        await flow.sendGoal()
        #expect(chat.briefs.map(\.goal) == ["Faster"])
        #expect(flow.state.hasChat)
    }

    @Test func aSecondTapDuringTheQuestionSendsOneGoal() async {
        let flow = await goal()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        let first = Task { await flow.sendGoal() }
        await setupEventually("the question shows") { gate.isReached }
        #expect(!flow.state.canSendGoal)
        #expect(chat.briefs.isEmpty)
        await flow.sendGoal()
        gate.open()
        await first.value
        #expect(person.asked == [false])
        #expect(chat.briefs.count == 1)
    }

    /// The question can need some time to load, and the screen works during that time.
    @Test func aGoalDoesNotGoToAnotherRepository() async {
        let flow = await goal()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        let send = Task { await flow.sendGoal() }
        await setupEventually("the question shows") { gate.isReached }
        flow.back()
        await pick(flow, 1)
        gate.open()
        await send.value
        #expect(chat.briefs.isEmpty)
        #expect(flow.state.step == .goal)
        #expect(flow.state.canSendGoal)
    }

    @Test func theStartOfAFlowAsksToo() async {
        let flow = await goal()
        await flow.sendGoal()
        var state = ChatModel.State()
        (state.phase, state.conversationID) = (.ready, "chat-1")
        flow.chatChanged(state)
        flow.openReview()
        await setupEventually("the review is ready") { flow.review?.state.canStart == true }
        flow.goToStart()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        person.answers = [false]
        let start = Task { await flow.review?.start() }
        await setupEventually("the question shows") { gate.isReached }
        // The way back would hide the start that the question is about.
        #expect(!flow.canGoBack)
        gate.open()
        await start.value
        #expect(person.asked == [false, false])
        #expect(server.submits.isEmpty)
        #expect(flow.state.step == .start)
        #expect(flow.canGoBack)
    }

    // MARK: Restart and copy

    enum Repeat: CaseIterable {
        case restart, copy

        var route: String { self == .restart ? "/restart" : "/agent/optimization/start" }
    }

    /// The server refuses the first calls, and then works.
    private func run(refusals: Int = 0) -> RunRepeatModel {
        var left = refusals
        server.intercept = {
            if $0.target.hasSuffix("/chat") { return .ok(["id": "chat-1"]) }
            if left > 0 {
                left -= 1
                return Self.missing
            }
            return .ok(["status": "queued", "tab": ["kind": "setup"]])
        }
        let model = RunRepeatModel(runID: "run-1", connection: server)
        model.requireConsent = { [person] in await person.ask($0) }
        return model
    }

    private func go(_ work: Repeat, _ model: RunRepeatModel) async {
        guard work == .restart else { return await model.copy() }
        model.askRestart()
        await model.confirm(.restart)
    }

    private func sends(_ work: Repeat) -> Int { server.requests.filter { $0.target.hasSuffix(work.route) }.count }

    @Test(arguments: Repeat.allCases) func aRepeatedRunAsksFirst(work: Repeat) async {
        let model = run()
        person.answers = [false]
        await go(work, model)
        #expect(server.requests.isEmpty)
        #expect(model.state == RunRepeatModel(runID: "run-1", connection: server).state)
        await go(work, model)
        #expect(person.asked == [false, false])
        #expect(sends(work) == 1)
        #expect(model.state.outcome != nil)
    }

    @Test(arguments: Repeat.allCases) func aSecondTapDuringTheQuestionRepeatsOneRun(work: Repeat) async {
        let model = run()
        let gate = SetupGate()
        person.beforeAnswer = { await gate.pass() }
        let first = Task { await go(work, model) }
        await setupEventually("the question shows") { gate.isReached }
        #expect(model.state.isBusy)
        await go(work, model)
        gate.open()
        await first.value
        #expect(person.asked == [false])
        #expect(sends(work) == 1)
        #expect(!model.state.isBusy)
    }

    @Test(arguments: Repeat.allCases) func aRefusedRepeatAsksAgainAndGoesOutOnce(work: Repeat) async {
        let model = run(refusals: 1)
        await go(work, model)
        #expect(person.asked == [false, true])
        #expect(sends(work) == 2)
        #expect(model.state.outcome != nil)
        #expect(model.state.problem == nil)
    }

    @Test(arguments: Repeat.allCases) func aRefusedRepeatStops(work: Repeat) async {
        let twice = run(refusals: 9)
        await go(work, twice)
        #expect(sends(work) == 2)
        #expect(twice.state.problem == .other(.consentNeeded))
        #expect(!twice.state.isBusy)

        let model = run(refusals: 9)
        person.answers = [true, false]
        await go(work, model)
        #expect(sends(work) == 3)
        #expect(model.state.problem == nil)
        #expect(model.state.outcome == nil)
        #expect(!model.state.isBusy)
    }
}
