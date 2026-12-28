import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct AIConsentTests {
    private let server = ConsentServer()

    private func prompt() async throws -> AIConsentPrompt {
        AIConsentPrompt(model: AIConsentModel(client: try await server.signedInClient()))
    }

    /// Waits for the main actor, where all state changes.
    private func wait(_ condition: () -> Bool) async throws {
        for _ in 0..<1000 where !condition() { try await Task.sleep(for: .milliseconds(2)) }
        if !condition() { throw URLError(.timedOut) }
    }

    @Test func aPersonWhoAllowedItSeesNoSheet() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(true))
        let prompt = try await prompt()
        #expect(await prompt.requireConsent())
        #expect(await prompt.requireConsent())
        #expect(!prompt.isPresented)
        #expect(await server.calls == [ConsentServer.read])
    }

    @Test func allowStoresTheTextVersionAndLetsThePromptGo() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        await server.set(ConsentServer.accept, ConsentServer.state(true))
        let prompt = try await prompt()
        let first = Task { await prompt.requireConsent() }
        try await wait { prompt.isPresented }
        let second = Task { await prompt.requireConsent() }
        while await server.calls.count < 2 { await Task.yield() }
        // The second load ends before the choice.
        try await Task.sleep(for: .milliseconds(20))
        await prompt.allow()
        #expect(await first.value)
        #expect(await second.value)
        #expect(!prompt.isPresented)
        let body = try JSONDecoder().decode([String: Int].self, from: #require(await server.bodies.last))
        #expect(body == ["text_version": AIConsentModel.textVersion])
    }

    @Test func notNowStopsThePromptAndAsksAgainNextTime() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        let prompt = try await prompt()
        for _ in 0..<2 {
            let choice = Task { await prompt.requireConsent() }
            try await wait { prompt.isPresented }
            prompt.notNow()
            #expect(await !choice.value)
            #expect(!prompt.isPresented)
        }
        #expect(await !server.calls.contains(ConsentServer.accept))
    }

    @Test func aFailedAllowKeepsTheSheetOpen() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        let prompt = try await prompt()
        let choice = Task { await prompt.requireConsent() }
        try await wait { prompt.isPresented }
        await prompt.allow()
        #expect(prompt.model.failure == .offline)
        #expect(prompt.isPresented)
        await server.set(ConsentServer.accept, ConsentServer.state(true))
        await prompt.allow()
        #expect(await choice.value)
        #expect(prompt.model.failure == nil)
    }

    @Test func aClosedSheetDoesNotTurnAnAllowOnItsWayIntoARefusal() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        await server.hold(ConsentServer.accept)
        let prompt = try await prompt()
        let choice = Task { await prompt.requireConsent() }
        try await wait { prompt.isPresented }
        let allow = Task { await prompt.allow() }
        await server.waitForHeld(ConsentServer.accept, 1)
        prompt.notNow()
        #expect(prompt.isPresented)
        await server.answer(ConsentServer.accept, number: 0, ConsentServer.state(true))
        await allow.value
        #expect(await choice.value)
    }

    @Test func aScreenThatGoesAwayEndsItsQuestion() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        let prompt = try await prompt()
        let choice = Task { await prompt.requireConsent() }
        try await wait { prompt.isPresented }
        choice.cancel()
        #expect(await !choice.value)
        try await wait { !prompt.isPresented }
    }

    /// The question can still load, be open, or have an "Allow" on its way.
    @Test(arguments: [ConsentServer.read, nil, ConsentServer.accept])
    func aPromptWithoutItsScreenAnswersNo(held: String?) async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        if let held { await server.hold(held) }
        let prompt = try await prompt()
        let choice = Task { await prompt.requireConsent() }
        if held == ConsentServer.read {
            await server.waitForHeld(ConsentServer.read, 1)
        } else {
            try await wait { prompt.isPresented }
        }
        let allow = held == ConsentServer.accept ? Task { await prompt.allow() } : nil
        if allow != nil { await server.waitForHeld(ConsentServer.accept, 1) }
        prompt.end()
        if let held {
            await server.answer(held, number: 0, ConsentServer.state(held == ConsentServer.accept))
        }
        await allow?.value
        #expect(await !choice.value)
        #expect(!prompt.isPresented)
    }

    /// The server ends the link while the sheet is open, and a send that waits would keep the old session.
    @Test func theEndOfTheSessionEndsASendThatWaits() async throws {
        let launch = Launch()
        await launch.server.set("/ai-consent", 200, ConsentServer.state(false).1)
        try await launch.run {
            try await launch.signIn()
            let model = try #require(launch.model.signedIn?.consent)
            let prompt = AIConsentPrompt(model: model)
            let choice = Task { await prompt.requireConsent() }
            try await wait { prompt.isPresented }
            await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
            await launch.model.appBecameActive()
            try await wait { launch.model.screen == .signIn }
            try await wait { !prompt.isPresented }
            #expect(await !choice.value)
            #expect(model.asking.isEmpty)
            // A send that starts late must not open a sheet again.
            #expect(await !prompt.requireConsent())
        }
    }

    @Test func noAnswerShowsTheFailureAndARetryGoesOn() async throws {
        let prompt = try await prompt()
        let choice = Task { await prompt.requireConsent() }
        try await wait { prompt.isPresented }
        #expect(prompt.model.status == .unknown)
        #expect(prompt.model.failure == .offline)
        await server.set(ConsentServer.read, ConsentServer.state(true))
        await prompt.retry()
        #expect(await choice.value)
    }

    @Test func aTextThatIsNewerThanTheAppAsksForAnUpdate() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false, version: AIConsentModel.textVersion + 1))
        let model = try await prompt().model
        await model.load()
        #expect(model.status == .updateRequired)
        await model.accept()
        #expect(await server.calls == [ConsentServer.read])
    }

    @Test func aTextThatChangedWhileTheSheetWasOpenIsNotAccepted() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(false))
        let model = try await prompt().model
        await model.load()
        await server.set(ConsentServer.accept, (409, #"{"code": "ai_consent.text_outdated"}"#))
        await server.set(ConsentServer.read, ConsentServer.state(false, version: AIConsentModel.textVersion + 1))
        await model.accept()
        #expect(model.status == .updateRequired)
        #expect(model.failure == nil)
    }

    @Test func aRefusedRouteAsksTheServerAgain() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(true))
        let prompt = try await prompt()
        #expect(await prompt.requireConsent())
        await server.set(ConsentServer.read, ConsentServer.state(false))
        let choice = Task { await prompt.requireConsent(wasRefused: true) }
        try await wait { prompt.isPresented }
        prompt.notNow()
        #expect(await !choice.value)
    }

    @Test func takeBackAsksAgainAndAFailureKeepsTheState() async throws {
        await server.set(ConsentServer.read, ConsentServer.state(true))
        let model = try await prompt().model
        await model.load()
        await model.withdraw()
        #expect(model.isAccepted)
        #expect(model.failure == .offline)
        await server.set(ConsentServer.withdraw, ConsentServer.state(false))
        await model.withdraw()
        #expect(model.status == .notAccepted(version: AIConsentModel.textVersion))
        #expect(model.failure == nil)
    }

    @Test(arguments: [ConsentServer.state(true), nil] as [(Int, String)?])
    func anOlderAnswerDoesNotReplaceANewerOne(older: (Int, String)?) async throws {
        await server.hold(ConsentServer.read)
        let model = try await prompt().model
        let first = Task { await model.load() }
        await server.waitForHeld(ConsentServer.read, 1)
        let second = Task { await model.load() }
        await server.waitForHeld(ConsentServer.read, 2)
        await server.answer(ConsentServer.read, number: 1, ConsentServer.state(false))
        await second.value
        await server.answer(ConsentServer.read, number: 0, older)
        await first.value
        #expect(model.status == .notAccepted(version: AIConsentModel.textVersion))
        #expect(model.failure == nil)
    }

    /// The load can start before the choice or during it. The server can read the state before it stores the choice.
    @Test(arguments: [true, false]) func aLoadDoesNotUndoAChoice(startsBefore: Bool) async throws {
        await server.set(ConsentServer.read, ConsentServer.state(true))
        let model = try await prompt().model
        await model.load()
        await server.hold(ConsentServer.read)
        await server.hold(ConsentServer.withdraw)
        var load: Task<Void, Never>?
        if startsBefore {
            load = Task { await model.load() }
            await server.waitForHeld(ConsentServer.read, 1)
        }
        let withdraw = Task { await model.withdraw() }
        await server.waitForHeld(ConsentServer.withdraw, 1)
        if !startsBefore {
            load = Task { await model.load() }
            await server.waitForHeld(ConsentServer.read, 1)
        }
        await server.answer(ConsentServer.withdraw, number: 0, ConsentServer.state(false))
        await withdraw.value
        await server.answer(ConsentServer.read, number: 0, ConsentServer.state(true))
        await load?.value
        #expect(!model.isAccepted)
    }

    @Test func theProviderListIsOneSentencePart() {
        #expect(AIConsentProviders.text(["A", "B", "C"], locale: Locale(identifier: "en_US")) == "A, B, and C")
        #expect(Set(AIConsentProviders.ownKey).count == AIConsentProviders.ownKey.count)
    }

    @Test func aMoneyErrorShowsNoTextOfTheServer() async throws {
        await server.set(
            ConsentServer.read, (402, #"{"code": "billing.insufficient_funds", "detail": "Add funds to start."}"#))
        let model = try await prompt().model
        await model.load()
        #expect(model.failure?.textKey == "mobile.money.balance_too_low")
    }
}
