import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct RunSetupStartsTests {
    let server = FakeSetupServer()
    let clock = SetupClock()

    private func store() throws -> RunSetupStore {
        let name = "run-setup-starts-\(UUID().uuidString)"
        return RunSetupStore(defaults: try #require(UserDefaults(suiteName: name)), account: "dana")
    }

    private func opened(_ starts: RunSetupStarts) async -> RunSetupReviewModel {
        let model = RunSetupReviewModel(
            conversationID: "chat-1", connection: server, writer: "phone-1", store: starts.store,
            pendingStart: starts.store.pendingStarts["chat-1"], pace: clock.pace)
        model.follow(by: starts) { _ in }
        model.open()
        await setupEventually("the review opens") { model.state.canStart }
        return model
    }

    /// Starts, closes the screen while the request is on its way, and then lets the server answer.
    private func closeDuringTheStart(
        _ starts: RunSetupStarts, _ answer: @escaping @MainActor () -> RunSetupResponse?
    ) async {
        let gate = SetupGate()
        server.intercept = { request in
            guard request.target.contains("/submit") else { return nil }
            await gate.pass()
            return answer()
        }
        let model = await opened(starts)
        let start = Task { await model.start() }
        await setupEventually("the start is on its way") { gate.isReached }
        model.close()
        starts.screenClosed()
        #expect(starts.shown == .init(conversationID: "chat-1", status: .sending))
        #expect(starts.store.pendingStarts["chat-1"] != nil)
        gate.open()
        await start.value
    }

    @Test func aStartThatWorksAfterTheCloseIsNews() async throws {
        let starts = RunSetupStarts(store: try store())
        var seen: [RunSetupStarts.Start?] = []
        starts.onChange = { seen.append($0) }
        await closeDuringTheStart(starts) { nil }
        #expect(starts.shown == .init(conversationID: "chat-1", status: .started(runID: "run-1")))
        #expect(seen.last == starts.shown)
        #expect(starts.store.pendingStarts.isEmpty)
        starts.dismiss()
        #expect(starts.shown == nil)
    }

    @Test func aSetupWithNoRunCanGoOnAfterARestartOfTheApp() async throws {
        let store = try store()
        RunSetupPatches(conversationID: "chat-1", connection: server, store: store).open()
        let starts = RunSetupStarts(store: store)
        #expect(starts.shown == .init(conversationID: "chat-1", status: .unfinished))
        starts.dismiss()
        #expect(starts.shown == nil)
        #expect(RunSetupStarts(store: store).shown == nil)
    }

    @Test func aStartedSetupIsNotOpenAnyMore() async throws {
        let store = try store()
        RunSetupPatches(conversationID: "chat-1", connection: server, store: store).open()
        let starts = RunSetupStarts(store: store)
        await (opened(starts)).start()
        #expect(starts.shown?.status == .started(runID: "run-1"))
        starts.dismiss()
        #expect(starts.shown == nil)
    }

    @Test func aRefusalAfterTheCloseSaysWhy() async throws {
        let starts = RunSetupStarts(store: try store())
        await closeDuringTheStart(starts) { .error(402, "billing.insufficient_funds") }
        #expect(starts.shown == .init(conversationID: "chat-1", status: .refused(.balanceEmpty)))
        #expect(starts.store.pendingStarts.isEmpty)
    }

    @Test func aStartWithNoAnswerStaysOpenAlsoAfterANewLaunch() async throws {
        let store = try store()
        let starts = RunSetupStarts(store: store)
        await closeDuringTheStart(starts) { .error(503, "x") }
        let open = RunSetupStarts.Start(conversationID: "chat-1", status: .noAnswer)
        #expect(starts.shown == open)
        starts.dismiss()
        #expect(starts.shown == open)

        let next = RunSetupStarts(store: store)
        #expect(next.shown == open)
        server.intercept = { _ in nil }
        let model = await opened(next)
        await model.start()
        #expect(next.shown?.status == .started(runID: "run-1"))
        // The person saw it on the screen, so it is no news after the close.
        next.screenClosed()
        #expect(next.shown == nil)
        #expect(server.runs.count == 1)
    }

    @Test func aCopyIntoTheChatEndsItsStartWithNoAnswer() async throws {
        let starts = RunSetupStarts(store: try store())
        await closeDuringTheStart(starts) { .error(503, "x") }
        starts.copied(into: "chat-1")
        #expect(starts.shown == nil)
        #expect(starts.store.pendingStarts.isEmpty)
        server.intercept = { _ in nil }
        #expect(await opened(starts).state.review != nil)
    }

    @Test func aReviewWithNoStartIsNoNews() async throws {
        let starts = RunSetupStarts(store: try store())
        let model = await opened(starts)
        model.setLimit(cents: 100)
        await model.refresh()
        #expect(starts.shown == nil)
    }

    @Test func aLateAnswerDoesNotBringBackWhatTheSignOutRemoved() async throws {
        let store = try store()
        let starts = RunSetupStarts(store: store)
        await closeDuringTheStart(starts) {
            store.removeAll()
            return .error(503, "x")
        }
        #expect(store.pendingStarts.isEmpty)
    }
}
