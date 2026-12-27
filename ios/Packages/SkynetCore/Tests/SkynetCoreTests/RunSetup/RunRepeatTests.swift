import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct RunRepeatTests {
    let server = FakeSetupServer()
    let model: RunRepeatModel

    init() {
        model = RunRepeatModel(runID: "run/1", connection: server)
        answer(["POST /optimizations/run%2F1/restart": .ok(["status": "pending"])])
    }

    private func answer(_ answers: [String: RunSetupResponse]) {
        server.intercept = { answers["\($0.method.rawValue) \($0.target)"] }
    }

    @Test func onlyAFailedOrCancelledRunCanRestart() {
        let states = RunStatus.known + [.unknown("new")]
        #expect(states.filter { RunRepeatModel.canRestart($0) } == [.failed, .cancelled])
    }

    @Test func aRestartAsksFirstAndGoesOutOnce() async {
        model.askRestart()
        #expect(model.state.prompt == .restart)
        #expect(server.requests.isEmpty)
        // SwiftUI can clear the prompt before the button works.
        model.dismissPrompt()
        async let first: Void = model.confirm(.restart)
        async let second: Void = model.confirm(.restart)
        _ = await (first, second)
        #expect(server.log == ["POST /optimizations/run%2F1/restart"])
        #expect(model.state.outcome == .restarted)
    }

    @Test(arguments: [
        ("optimization.cannot_resubmit_payload", RunRepeatModel.Problem.restartNeedsCopy),
        ("optimization.retry_wrong_status", .stateChanged),
        ("optimization.restart_target_retired", .cannotRestart),
        ("optimization.retry_no_payload", .cannotRestart),
        ("other", .other(.other(status: 409))),
    ])
    func aRefusedRestartHasAReason(code: String, problem: RunRepeatModel.Problem) async {
        answer(["POST /optimizations/run%2F1/restart": .error(409, code)])
        model.askRestart()
        await model.confirm(.restart)
        #expect(model.state.problem == problem)
        #expect(model.state.outcome == nil)
    }

    @Test func aLostRestartIsNotRepeated() async {
        server.isOnline = false
        model.askRestart()
        await model.confirm(.restart)
        #expect(model.state.problem == .unconfirmed)
        #expect(server.requests.count == 1)
    }

    @Test func aCopyGoesIntoTheChatOfTheRun() async throws {
        answer([
            "GET /optimizations/run%2F1/chat": .ok(["id": "chat-1"]),
            "POST /agent/optimization/start": .ok(["status": "queued", "tab": ["kind": "setup"]]),
        ])
        await model.copy()
        #expect(model.state.outcome == .copied(conversationID: "chat-1"))
        let body = try SetupJSON(data: server.requests[1].body!)
        #expect(body["conversation_id"].string == "chat-1")
        #expect(body["clone_from"].string == "run/1")
        #expect(body["replace"].bool == false)
        #expect(!server.log.contains { $0.hasSuffix("/clone") || $0.hasSuffix("/retry") })
    }

    @Test func aCopyOverASetupAsksFirst() async throws {
        server.intercept = { request in
            guard let body = request.body else { return .ok(["id": "chat-2"]) }
            let replace = try? SetupJSON(data: body)["replace"].bool
            return replace == true ? .ok(["status": "queued"]) : .ok(["status": "error", "code": "setup_in_progress"])
        }
        await model.copy()
        #expect(model.state.prompt == .replaceSetup)
        #expect(model.state.outcome == nil)
        await model.confirm(.replaceSetup)
        #expect(model.state.outcome == .copied(conversationID: "chat-2"))
        // The chat is known after the first look.
        #expect(server.requests.count == 3)
    }

    @Test func aRunWithNoChatNeedsOne() async {
        answer(["GET /optimizations/run%2F1/chat": .error(404, "agent.conversation.not_found")])
        await model.copy()
        #expect(model.state.problem == .needsChat)
        #expect(!model.state.isBusy)
    }

    /// The run uses a part of the Mac app. The person owns it, so it is no question of access.
    @Test func aCopyOfARunOfTheMacAppPointsToTheComputer() async {
        answer([
            "GET /optimizations/run%2F1/chat": .ok(["id": "chat-1"]),
            "POST /agent/optimization/start": .error(403, "auth.phone_route_not_allowed"),
        ])
        await model.copy()
        #expect(model.state.problem?.text == RunSetupText("computer.title"))
        #expect(model.state.outcome == nil)
        // The refusal of another call says nothing about the run.
        answer(["GET /optimizations/run%2F1/chat": .error(403, "auth.phone_route_not_allowed")])
        await model.copy()
        #expect(model.state.problem == .other(.other(status: 403)))
    }

    @Test(arguments: [
        ("clone_not_found", RunRepeatModel.Problem.cannotCopy), ("chat_not_found", .needsChat),
        ("storage_full", .other(.storageFull)), ("setup_too_large", .other(.storageFull)),
        ("later", .other(.other(status: nil))),
    ])
    func aRefusedCopyHasAReason(code: String, problem: RunRepeatModel.Problem) async {
        answer([
            "GET /optimizations/run%2F1/chat": .ok(["id": "chat-2"]),
            "POST /agent/optimization/start": .ok(["status": "error", "code": code]),
        ])
        await model.copy()
        #expect(model.state.problem == problem)
        #expect(model.state.outcome == nil)
    }
}
