import Foundation
import SkynetCore
import Testing
import UIKit
@testable import Skynet

/// Answers from a table by the path of the request. A path that is not in the table gets no answer.
private final class FakeConnection: RunSetupConnection, @unchecked Sendable {
    private let lock = NSLock()
    private var answers: [String: String]

    init(_ answers: [String: String]) { self.answers = answers }

    func set(_ path: String, _ answer: String?) { lock.withLock { answers[path] = answer } }

    func send(_ request: RunSetupRequest) async throws -> RunSetupResponse {
        let path = String(request.target.prefix { $0 != "?" })
        guard let answer = lock.withLock({ answers[path] }) else { throw URLError(.timedOut) }
        return RunSetupResponse(status: 200, body: Data(answer.utf8))
    }
}

/// No answer at all.
private struct SilentChat: ChatRequestSender, EventStreamConnection {
    func send(_ request: URLRequest) async throws -> (status: Int, body: Data) { throw URLError(.timedOut) }
    func open(_ request: URLRequest) async throws -> EventStream { throw URLError(.timedOut) }
}

@MainActor
private final class ClosedSheet: GitHubSignInSheet {
    func open(_ url: URL, callbackScheme: String) async throws -> URL? { nil }
}

@MainActor
@Suite struct RunSetupScreenTests {
    private let connection = FakeConnection([
        "/connectors": #"{"connectors":[{"provider":"github","connected":true,"status":"connected","oauth_available":true}]}"#,
        "/wizard/setup-draft/lock": #"{"held":true,"holder":"x","agent":false,"expires_at":null}"#,
        "/wizard/setup-draft/review":
            #"{"revision":1,"goal":"Faster","repository":"octo/parser","branch":"main","max_cost_cents":300,"ready":true,"models":[{"role":"reflection_model","name":"a/b","current":{"token_source":"managed"},"choices":[{"token_source":"managed"}]}]}"#,
        "/billing/wallet": #"{"balance_cents":1000}"#,
    ])

    private func model(
        _ store: RunSetupStore, on server: (any RunSetupConnection)? = nil,
        chat: any ChatRequestSender & EventStreamConnection = ChatFakeServer(), pages: ChatPages? = nil,
        conversationID: String? = "chat-1", consent: AIConsentPrompt? = nil
    ) throws -> RunSetupScreenModel {
        let host = try #require(URL(string: "https://api.example.com"))
        return RunSetupScreenModel(
            connection: server ?? connection, callback: try #require(GitHubCallback(urlScheme: "skynet-ios")),
            sheet: ClosedSheet(), chat: RunSetupChatStore(pages: pages ?? ChatPages(host: host, connection: chat)),
            starts: RunSetupStarts(store: store),
            conversationID: conversationID, consent: consent)
    }

    private func emptyStore() throws -> RunSetupStore {
        let name = "run-setup-flow-tests"
        let defaults = try #require(UserDefaults(suiteName: name))
        defaults.removePersistentDomain(forName: name)
        return RunSetupStore(defaults: defaults, account: "dana")
    }

    /// Goes to the chat of the goal step.
    private func sendGoal(_ model: RunSetupScreenModel) async throws {
        await model.flow.enterForeground()
        await model.flow.picker.load()
        await model.flow.picker.choose(try #require(model.picker.repositories.first))
        model.flow.confirmRepository()
        model.flow.setGoal(" A faster parser ", measure: "The time of the test")
        await model.flow.sendGoal()
    }

    private func waitUntil(_ check: () -> Bool) async throws {
        for _ in 0..<1000 where !check() { try await Task.sleep(for: .milliseconds(2)) }
        #expect(check())
    }

    @Test func theGoalAndTheStartAskForTheConsent() async throws {
        let server = ConsentServer()
        await server.set(ConsentServer.read, ConsentServer.state(false))
        await server.set(ConsentServer.accept, ConsentServer.state(true))
        let consent = AIConsentModel(client: try await server.signedInClient())
        let host = try #require(URL(string: "https://api.example.com"))
        let pages = ChatPages(host: host, connection: ChatFakeServer(), consent: consent)
        let prompt = AIConsentPrompt(model: consent)
        let model = try model(
            emptyStore(), on: RunSetupFakeServer(), pages: pages, conversationID: nil, consent: prompt)

        let refused = Task { try await sendGoal(model) }
        try await waitUntil { prompt.isPresented }
        prompt.notNow()
        try await refused.value
        #expect(!model.state.hasChat)
        #expect(model.chat.page == nil)
        #expect(model.state.goal == " A faster parser ")

        let allowed = Task { await model.flow.sendGoal() }
        try await waitUntil { prompt.isPresented }
        await prompt.allow()
        await allowed.value
        #expect(model.state.conversationID == "chat")
        // The chat page shares the answer, so the person reads one question.
        #expect(try #require(model.chat.page).consent?.isPresented == false)
        #expect(await server.calls.filter { $0 == ConsentServer.accept }.count == 1)
        model.chat.leave()
    }

    @Test func theInstalledVariantCanSignIn() {
        #expect(GitHubCallback(urlScheme: AppConfiguration.current.urlScheme) != nil)
    }

    @Test func theScreenShowsTheReviewAndKeepsAnOpenStart() async throws {
        let name = "run-setup-screen-tests"
        let defaults = try #require(UserDefaults(suiteName: name))
        defaults.removePersistentDomain(forName: name)
        defer { defaults.removePersistentDomain(forName: name) }
        let store = RunSetupStore(defaults: defaults, account: "dana")

        let first = try model(store)
        #expect(first.state.step == .connect)
        await first.flow.enterForeground()
        #expect(first.state.step == .review)
        try await waitUntil { first.review?.canStart == true }
        #expect(first.review?.limitCents == 300)
        first.flow.goToStart()
        // The submit gets no answer.
        await first.flow.review?.start()
        #expect(first.review?.pendingStart != nil)
        #expect(store.pendingStarts["chat-1"] == first.review?.pendingStart)

        // A late change of the old screen does not bring back what the sign-out removed.
        let kept = store.pendingStarts["chat-1"]
        store.removeAll()
        await first.flow.review?.start()
        #expect(first.review?.pendingStart == kept)
        #expect(store.pendingStarts.isEmpty)
        store.keep(kept, conversationID: "chat-1")

        let second = try model(store)
        await second.flow.enterForeground()
        #expect(second.state.step == .start)
        connection.set("/wizard/setup-draft/submit", #"{"optimization_id":"run-1"}"#)
        await second.flow.review?.start()
        #expect(second.state.startedRunID == "run-1")
        #expect(second.review?.startedRunID == "run-1")
        #expect(store.pendingStarts.isEmpty)
    }

    /// With the fake servers of the smoke test.
    @Test func aPersonGoesFromARepositoryToAStartedRun() async throws {
        let server = RunSetupFakeServer()
        let model = try model(emptyStore(), on: server, conversationID: nil)
        try await sendGoal(model)
        let page = try #require(model.chat.page)
        #expect(page.input.state.place.repository == "octo/parser")
        #expect(page.input.state.place.branch == "main")
        #expect(model.state.conversationID == "chat")
        #expect(page.input.state.text == "")
        #expect(page.composer.setup != nil)
        try await waitUntil { !page.input.state.approvals.isEmpty }
        await page.composer.choose(.once, approval: try #require(page.input.state.approvals.first?.id))
        try await waitUntil { !page.chat.page.isWorking && page.chat.page.turnID == nil }

        // The view tells the flow about the chat. Without it, nobody knows that the setup is saved.
        #expect(!model.state.canOpenReview)
        model.flow.chatChanged(page.chat.model.state)
        try await waitUntil { model.state.canOpenReview }
        model.flow.openReview()
        try await waitUntil { model.review?.canStart == true }
        model.flow.askForChange()
        model.chat.open("chat")
        #expect(model.state.step == .goal)
        #expect(model.chat.page === page)
        model.flow.openReview()
        try await waitUntil { model.review?.canStart == true }
        model.flow.goToStart()
        await model.flow.review?.start()
        #expect(model.state.startedRunID == "run-1")
        #expect(await server.runs.count == 1)
        page.composer.stop()
    }

    @Test func aGoalWithNoAnswerWaitsInTheChat() async throws {
        let model = try model(emptyStore(), on: RunSetupFakeServer(), chat: SilentChat(), conversationID: nil)
        try await sendGoal(model)
        let page = try #require(model.chat.page)
        #expect(model.state.hasChat)
        #expect(model.state.conversationID == nil)
        #expect(page.input.state.notice != nil)
        #expect(page.input.state.text.contains("\nA faster parser\n\n"))
        #expect(page.input.state.text.hasSuffix("\nThe time of the test"))

        // Another repository starts with an empty chat.
        model.flow.back()
        await model.flow.picker.choose(try #require(model.picker.repositories.first))
        model.flow.picker.chooseBranch("main")
        model.flow.confirmRepository()
        #expect(model.chat.page === page)
        model.chat.leave()
        #expect(model.chat.page == nil)
        // The page can stay for the Chat tab, where the chat is a normal one.
        #expect(page.composer.setup == nil)
    }

    /// The app asks for notifications after the first turn. One message counts one time.
    @Test func theFirstMessageOfASetupTellsThatATurnStarted() async throws {
        var count = 0
        let host = try #require(URL(string: "https://api.example.com"))
        let pages = ChatPages(host: host, connection: ChatFakeServer(), onTurnAccepted: { count += 1 })
        let model = try model(emptyStore(), on: RunSetupFakeServer(), pages: pages, conversationID: nil)
        try await sendGoal(model)
        #expect(model.state.conversationID == "chat")
        #expect(count == 1)
        model.chat.open("chat")
        #expect(count == 1)
        model.chat.leave()
    }

    @Test func theChatTabCanStopTheTurnOfAClosedSetup() async throws {
        let host = try #require(URL(string: "https://api.example.com"))
        let pages = ChatPages(host: host, connection: ChatFakeServer())
        let draft = pages.newChat()
        draft.composer.setText("My own draft")
        let model = try model(emptyStore(), on: RunSetupFakeServer(), pages: pages, conversationID: nil)
        try await sendGoal(model)
        let chat = model.chat
        #expect(draft.input.state.text == "My own draft")
        let page = try #require(chat.page)
        try await waitUntil { page.composer.canStop }
        #expect(pages.newChat() === draft)
        chat.leave()
        #expect(chat.page == nil)
        #expect(pages.chat("chat") === page)
        #expect(page.composer.canStop)
    }

    /// The keys that the views and SkynetCore use. A key with no text shows as the key.
    @Test(arguments: ["en", "he", "ar", "de"]) func eachTextIsInTheApp(language: String) throws {
        let path = try #require(Bundle.main.path(forResource: language, ofType: "lproj"))
        let bundle = try #require(Bundle(path: path))
        let blockers: [RunSetupBlocker] = [
            .choosePayment(role: "x"), .keyFails(role: "x", provider: "y"), .creditFails(role: "x"), .limitMissing,
            .limitAboveBalance,
            .balanceEmpty,
        ]
        let parts: [RunSetupDesktopPart] = [
            .metricCode, .inputs, .localFolder, .localCLI, .shinkaEvolve, .engineSettings, .newSecret(name: nil),
            .newSecret(name: "x"), .secretHost(name: "x"), .other("x"),
        ]
        let fields: [RunSetupField] = [
            .goal, .repository, .paths, .localFolder, .inputs, .engine, .model, .metric, .other("x"),
        ]
        let problems: [RunSetupProblem] = [
            .noConnection, .gitHubNeeded, .consentNeeded, .balanceEmpty, .limitTooLow, .notCovered, .keyFailed,
            .setupChanged, .openOnAnotherDevice, .fieldMissing, .onComputer, .checkFailed, .tooManyRuns, .storageFull,
            .notFound, .other(status: nil), .other(status: 401), .other(status: 403), .other(status: 429),
            .other(status: 500),
        ]
        let sentences: [RunSetupText] = [
            GitHubConnectModel.Notice.cancelled.text, GitHubConnectModel.Notice.declined.text,
            GitHubConnectModel.Notice.wrongAnswer.text, GitHubConnectModel.Notice.notConnectedYet.text,
            RunSetupReviewModel.Notice.changeUnconfirmed.text, RunSetupReviewModel.Notice.startUnconfirmed.text,
        ]
        let prompts: [RunRepeatModel.Prompt] = [.restart, .replaceSetup]
        let repeatProblems: [RunRepeatModel.Problem] = [
            .stateChanged, .restartNeedsCopy, .cannotRestart, .cannotCopy, .needsComputer, .needsChat, .unconfirmed,
        ]
        let texts =
            prompts.flatMap { [$0.title, $0.explanation, $0.action] } + repeatProblems.map(\.text) +
            RunSetupFlow.Step.allCases.map(\.title) + blockers.map(\.text) + parts.map(\.text) + fields.map(\.text)
            + problems.map(\.text) + sentences + [RunSetupLease.otherDevice, .agent].compactMap(\.text)
        for text in texts {
            let value = bundle.localizedString(forKey: text.key, value: nil, table: nil)
            #expect(value != text.key && !value.isEmpty, "\(text.key)")
            #expect(value.contains("%") == (text.argument != nil), "\(text.key)")
        }
    }
}
