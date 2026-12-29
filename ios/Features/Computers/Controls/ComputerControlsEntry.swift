import Foundation
import SkynetCore
#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI
#endif

/// The controls panel of a chat, its plan card and "Allow for this session".
final class ComputerControlsEntry: ComputerPanelEntry {
    let link: any ComputerControlling
    let controls: ComputerControls
    let allowance: ComputerSessionAllowance

    init(context: ComputerPanelContext) {
        link = ComputerControlsLink(context: context)
        let confirming = ComputerControlsUnlock(context: context)
        controls = ComputerControls(computer: link, confirming: confirming)
        allowance = ComputerSessionAllowance(computer: link, confirming: confirming)
    }

    /// The plan card needs the state also when the panel is closed.
    func contextChanged() { Task { [controls] in await controls.load() } }

    #if canImport(SwiftUI) && canImport(UIKit)
    var view: AnyView { AnyView(ComputerControlsPanel(controls: controls)) }

    /// It is always there, because the second tap of "Allow for this session" and its result must stay
    /// when the card of the request goes away.
    var card: AnyView? { AnyView(ComputerControlsCard(controls: controls, allowance: allowance)) }

    func accessory(for approval: ComputerChatApproval) -> AnyView? {
        AnyView(ComputerSessionAllowButton(allowance: allowance, request: approval))
    }
    #endif
}

#if canImport(SwiftUI) && canImport(UIKit)
private struct ComputerControlsCard: View {
    let controls: ComputerControls
    let allowance: ComputerSessionAllowance

    var body: some View {
        VStack(spacing: 12) {
            if controls.state?.plan != nil || controls.problem != nil {
                // The Markdown block of SkynetUI replaces the text (SKY-1743).
                ComputerPlanCard(controls: controls) { Text(verbatim: ComputerProposedPlan.shown($0)) }
                    .computerCard()
            }
            if allowance.failure != nil { ComputerSessionFailureRow(allowance: allowance).computerCard() }
        }
        .computerSessionAllowance(allowance)
    }
}
#endif

extension ComputerProposedPlan {
    /// The complete plan with visible marks. Each line has its own direction.
    static func shown(_ markdown: String) -> String {
        markdown.unicodeScalars.split(separator: "\n", omittingEmptySubsequences: false)
            .map { line in
                let text = String(line.last == "\r" ? line.dropLast() : line)
                return ComputerText.name(text.replacing("\t", with: "    "))
            }
            .joined(separator: "\n")
    }
}

@MainActor
private struct ComputerControlsUnlock: ComputerControlsConfirming {
    let context: ComputerPanelContext

    func confirm(_ confirmation: ComputerControlsConfirmation) async throws {
        do {
            switch confirmation {
            case .openKey: try await context.unlock.unlock(context.computer.id)
            case .askAgain: try await context.unlock.askAgain(context.computer.id)
            }
        } catch UnlockFailure.noPasscode {
            throw ComputerControlsConfirmError.noPasscode
        } catch {
            throw ComputerControlsConfirmError.cancelled
        }
    }
}

/// Sends the `controls` commands of one chat to the computer.
@MainActor
private final class ComputerControlsLink: ComputerControlling {
    let context: ComputerPanelContext
    /// The settings of the last read. The computer answers a change with no settings.
    private var settings: ComputerControlSettings?

    init(context: ComputerPanelContext) { self.context = context }

    var access: ComputerControlsAccess? {
        guard let policy = context.policy, policy.allowedGroups.contains(.controls) else { return nil }
        return ComputerControlsAccess(
            isConnected: context.connection == .connected, hasConsent: context.hasConsent,
            highestMode: policy.highestMode, allowsSessionApproval: policy.allowsSessionApproval)
    }

    func isWaiting(_ request: ComputerChatApproval) -> Bool {
        context.status?.approvals.contains(request) == true && !context.answeredHere.contains(request.id)
    }

    func state() async throws -> ComputerControlsState {
        let answer = try await send { try RemoteCommand(.controlsRead, chatID: context.chatID) }
        guard let read = try? JSONDecoder().decode(ControlsAnswer.self, from: answer), let settings = read.settings else {
            throw ComputerControlsError.refused("bad_answer")
        }
        self.settings = settings
        return ComputerControlsState(
            settings: settings, models: read.models.map(\.choice),
            // While a turn runs, the chat shows the mode of this turn.
            runningMode: context.status.flatMap { $0.turnID == nil ? nil : $0.mode },
            plan: read.plan.map { .init(id: $0.plan_id, turnID: $0.turn_id, markdown: $0.text, isComplete: $0.complete) })
    }

    func change(_ change: ComputerControlChange) async throws -> ComputerControlSettings {
        let chatID = context.chatID
        try await send {
            switch change {
            case .model(let id): try RemoteCommand(.controlsModel, chatID: chatID, body: ["model": id])
            case .effort(let level):
                try RemoteCommand(.controlsEffort, chatID: chatID, body: level.map { ["effort": $0] } ?? [:])
            case .fastAnswers(let isOn): try RemoteCommand(.controlsFast, chatID: chatID, body: ["fast": isOn])
            case .mode(let mode):
                try RemoteCommand(.controlsPermissionMode, chatID: chatID, body: ["permission_mode": mode.rawValue])
            case .planMode(let isOn):
                try RemoteCommand(.controlsPlanMode, chatID: chatID, body: ["plan_mode": isOn])
            }
        }
        return try changed {
            switch change {
            case .model(let id): $0.model = id
            case .effort(let level): $0.effort = level
            case .fastAnswers(let isOn): $0.isFast = isOn
            case .mode(let mode): $0.mode = mode
            case .planMode(let isOn): $0.isPlanning = isOn
            }
        }
    }

    func approve(_ plan: ComputerProposedPlan, mode: ComputerChatMode) async throws -> ComputerControlSettings {
        try await answer(
            plan, ["plan_id": plan.id, "decision": "approve", "permission_mode": mode.rawValue])
        return try changed {
            $0.mode = mode
            $0.isPlanning = false
        }
    }

    func revise(_ plan: ComputerProposedPlan, feedback: String) async throws -> ComputerControlSettings {
        try await answer(plan, ["plan_id": plan.id, "decision": "feedback", "text": feedback])
        return try changed { _ in }
    }

    func allowForSession(_ request: ComputerChatApproval) async throws {
        // The chat then takes no second answer, and does not call this answer the one of another device.
        context.answeredHere.insert(request.id)
        do {
            try await send {
                guard let approval = request.request else { throw RemoteControlError.tooLargeToShow }
                return try .approve(approval, chatID: context.chatID, forSession: true)
            }
        } catch {
            context.answeredHere.remove(request.id)
            throw error
        }
    }

    private func answer(_ plan: ComputerProposedPlan, _ body: [String: String]) async throws {
        try await send {
            try RemoteCommand(.controlsAnswerPlan, chatID: context.chatID, turnID: plan.turnID, body: body)
        }
    }

    /// The settings after a command that worked. The controls read all of them again after it, because a new
    /// model can also change the other settings.
    private func changed(_ change: (inout ComputerControlSettings) -> Void) throws -> ComputerControlSettings {
        guard var settings else { throw ComputerControlsError.answerLost }
        change(&settings)
        self.settings = settings
        return settings
    }

    @discardableResult
    private func send(_ command: () throws -> RemoteCommand) async throws -> Data {
        do {
            return try await context.relay.send(command(), timeout: .seconds(60))
        } catch {
            throw Self.error(RelayFailure(error))
        }
    }

    private static func error(_ failure: RelayFailure) -> ComputerControlsError {
        switch failure {
        case .answerLost, .sessionEnded, .badEvent, .eventExpired: .answerLost
        case .noConsent: .refused("no_consent")
        // The computer has the command and does not know its result.
        case .refused("in_progress", _), .refused("result_unknown", _): .answerLost
        case .refused(let code, let reason): .refused(reason.isEmpty ? code : reason)
        case .unreachable, .offline, .removed, .limit, .updateNeeded, .keyChanged, .locked: .notSent
        }
    }
}

/// The answer of `controls.read` in `protocol.schema.json`.
private struct ControlsAnswer: Decodable {
    struct Model: Decodable {
        let model, label: String
        let efforts, permission_modes: [String]
        let fast, plan_mode: Bool
    }

    struct Plan: Decodable {
        let turn_id, plan_id, text: String
        let complete: Bool
    }

    let permission_mode: String
    let model, effort: String?
    let plan_mode, fast: Bool
    let models: [Model]
    let plan: Plan?

    /// Nothing for a mode that this version cannot explain.
    var settings: ComputerControlSettings? {
        ComputerChatMode(name: permission_mode).map {
            ComputerControlSettings(model: model, effort: effort, isFast: fast, mode: $0, isPlanning: plan_mode)
        }
    }
}

extension ControlsAnswer.Model {
    fileprivate var choice: ComputerControlModel {
        ComputerControlModel(
            id: model, name: label, efforts: efforts, hasFastAnswers: fast,
            modes: permission_modes.compactMap(ComputerChatMode.init(name:)), hasPlanMode: plan_mode)
    }
}
