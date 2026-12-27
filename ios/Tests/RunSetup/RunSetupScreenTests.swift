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

private struct FakeChat: RunSetupChat {
    func begin(_ brief: RunSetupBrief) async throws -> String { "chat-1" }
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
            #"{"revision":1,"goal":"Faster","repository":"octo/parser","branch":"main","max_cost_cents":300,"models":[{"role":"reflection","name":"a/b","token_source":"managed","payment_choices":[{"token_source":"managed"}]}]}"#,
        "/billing/wallet": #"{"balance_cents":1000}"#,
    ])

    private func model(_ store: RunSetupStore) throws -> RunSetupScreenModel {
        RunSetupScreenModel(
            connection: connection, callback: try #require(GitHubCallback(urlScheme: "skynet-ios")),
            sheet: ClosedSheet(), chat: FakeChat(), store: store, conversationID: "chat-1")
    }

    private func waitUntil(_ check: () -> Bool) async throws {
        for _ in 0..<1000 where !check() { try await Task.sleep(for: .milliseconds(2)) }
        #expect(check())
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

    /// The keys that the views and SkynetCore use. A key with no text shows as the key.
    @Test(arguments: ["en", "he", "ar", "de"]) func eachTextIsInTheApp(language: String) throws {
        let path = try #require(Bundle.main.path(forResource: language, ofType: "lproj"))
        let bundle = try #require(Bundle(path: path))
        let blockers: [RunSetupBlocker] = [
            .choosePayment(role: "x"), .keyFails(role: "x", provider: "y"), .limitMissing, .limitAboveBalance,
            .balanceEmpty,
        ]
        let parts: [RunSetupDesktopPart] = [
            .metricCode, .metricHardening, .datasetUpload, .columnMapping, .localFolder, .localCLI, .shinkaEvolve,
            .engineSettings, .newSecret(name: nil), .newSecret(name: "x"), .other("x"),
        ]
        let fields: [RunSetupField] = [.goal, .repository, .localFolder, .inputs, .model, .metric, .other("x")]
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
            .stateChanged, .restartNeedsCopy, .cannotRestart, .cannotCopy, .needsChat, .unconfirmed,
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
