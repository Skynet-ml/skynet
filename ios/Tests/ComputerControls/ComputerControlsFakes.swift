import Foundation
import SkynetCore

@testable import Skynet

/// Holds calls until a test lets them go on.
@MainActor
final class Hold {
    var isOn = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func pass() async {
        if isOn { await withCheckedContinuation { waiting.append($0) } }
    }
    func waitFor(_ count: Int = 1) async {
        while waiting.count < count { await Task.yield() }
    }
    /// Lets one call go on. The calls after it still wait.
    func release(_ index: Int = 0) { waiting.remove(at: index).resume() }
}

/// A computer with one chat. It keeps each command that arrives, and a test sets what it answers.
@MainActor
final class FakeControlsComputer: ComputerControlling {
    enum Command: Equatable {
        case change(ComputerControlChange)
        case approve(String, ComputerChatMode)
        case revise(String, String)
        case allow(ComputerChatApproval)
    }

    var access: ComputerControlsAccess? = ComputerControlsAccess(highestMode: .auto, allowsSessionApproval: true)
    var current: ComputerControlsState
    var waiting: [ComputerChatApproval] = []
    var stateError: (any Error)?
    /// The computer does not do the next command.
    var commandError: (any Error)?
    /// The computer does the next command, but its answer does not come.
    var losesAnswer = false
    /// A state answers with the content from its start.
    let states = Hold()
    let commands = Hold()
    private(set) var sent: [Command] = []
    private(set) var loads = 0

    init(_ state: ComputerControlsState = .sample) { current = state }

    func isWaiting(_ request: ComputerChatApproval) -> Bool { waiting.contains(request) }

    func state() async throws -> ComputerControlsState {
        loads += 1
        let answer = current
        let error = stateError
        await states.pass()
        if let error { throw error }
        return answer
    }

    func change(_ change: ComputerControlChange) async throws -> ComputerControlSettings {
        try await run(.change(change)) {
            switch change {
            case .model(let id): current.settings.model = id
            case .effort(let level): current.settings.effort = level
            case .fastAnswers(let isOn): current.settings.isFast = isOn
            case .mode(let mode): current.settings.mode = mode
            case .planMode(let isOn): current.settings.isPlanning = isOn
            }
        }
    }

    func approve(_ plan: ComputerProposedPlan, mode: ComputerChatMode) async throws -> ComputerControlSettings {
        try await run(.approve(plan.id, mode)) {
            current.settings.mode = mode
            current.settings.isPlanning = false
            current.plan = nil
        }
    }

    func revise(_ plan: ComputerProposedPlan, feedback: String) async throws -> ComputerControlSettings {
        try await run(.revise(plan.id, feedback)) { current.plan = nil }
    }

    func allowForSession(_ request: ComputerChatApproval) async throws {
        _ = try await run(.allow(request)) { waiting.removeAll { $0 == request } }
    }

    private func run(_ command: Command, _ work: () -> Void) async throws -> ComputerControlSettings {
        sent.append(command)
        if let commandError {
            self.commandError = nil
            await commands.pass()
            throw commandError
        }
        work()
        let answer = current.settings
        await commands.pass()
        if losesAnswer {
            losesAnswer = false
            throw ComputerControlsError.answerLost
        }
        return answer
    }
}

/// The question of Face ID.
@MainActor
final class FakeControlsConfirming: ComputerControlsConfirming {
    var error: (any Error)?
    let questions = Hold()
    private(set) var asked: [ComputerControlsConfirmation] = []

    func confirm(_ confirmation: ComputerControlsConfirmation) async throws {
        asked.append(confirmation)
        await questions.pass()
        if let error { throw error }
    }
}

extension ComputerControlsState {
    static let sample = ComputerControlsState(
        settings: ComputerControlSettings(
            model: "codex-cli/gpt", effort: nil, isFast: false, mode: .supervised, isPlanning: true),
        models: [
            ComputerControlModel(
                id: "codex-cli/gpt", name: "GPT", efforts: ["low", "high"], hasFastAnswers: true,
                modes: ComputerChatMode.allCases, hasPlanMode: true),
            ComputerControlModel(
                id: "kiro/auto", name: "Kiro", efforts: [], hasFastAnswers: false,
                modes: [.supervised, .fullAccess], hasPlanMode: false),
        ],
        runningMode: nil, plan: ComputerProposedPlan(id: "p1", markdown: "# Plan"))
}

extension ComputerChatApproval {
    static func sample(_ id: String = "c1", text: String? = "make test", reach: Reach? = .kind) -> Self {
        Self(
            id: id, turnID: "t1", kind: .command, tool: "bash", command: text, folder: "f1", sessionReach: reach,
            request: .sample(id, text: text ?? ""))
    }

    /// A request of a helper. The helper can run on another CLI than the chat, so it has its own reach.
    static func helper(_ id: String, reach: Reach?) -> Self {
        Self(.sample(id, text: "make test", helper: "Reviewer", reach: reach))
    }
}

extension RemoteApproval {
    static func sample(
        _ id: String, text: String, helper: String? = nil, reach: ComputerChatApproval.Reach? = nil
    ) -> Self {
        var fields: [String: Any] = [
            "turn_id": "t1", "call_id": id, "kind": "command", "tool": "bash", "title": "Run", "detail": "",
            "reason": "", "arguments": text, "folder_id": "f1", "folder_name": "web",
            "choices": ["accept", "accept_for_session", "decline"], "session_warning": "", "complete": true,
        ]
        if let helper { fields["subagent"] = ["id": "h1", "name": helper] }
        if let reach { fields["session_reach"] = reach.rawValue }
        // swiftlint:disable:next force_try
        return try! JSONDecoder().decode(Self.self, from: JSONSerialization.data(withJSONObject: fields))
    }
}

/// Keeps the commands and gives the answers of the computer.
@MainActor
final class ControlsRelay: ComputerRelay {
    /// What the computer sends when its own answer breaks the protocol.
    nonisolated static let badAnswer = RelayFailure.refused(code: "failed", reason: "bad_answer")

    private(set) var sent: [RemoteCommand] = []
    var error: RelayFailure?
    var controls = """
        {"permission_mode":"supervised","plan_mode":true,"fast":false,"model":"big","effort":"high",
        "models":[{"model":"big","label":"Big","efforts":["low","high"],"fast":true,
        "permission_modes":["supervised","auto","mode_of_a_new_version"],"plan_mode":true}],
        "plan":{"turn_id":"t9","plan_id":"p9","text":"# Plan","complete":true}}
        """

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        sent.append(command)
        if let error { throw error }
        return Data((command.type == .controlsRead ? controls : "{}").utf8)
    }

    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}
