import Foundation
import SkynetCore
#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI
#endif

/// The controls panel of a chat, its plan card and "Allow for this session".
final class ComputerControlsEntry: ComputerPanelEntry {
    let controls: ComputerControls
    let allowance: ComputerSessionAllowance

    init(context: ComputerPanelContext) {
        let link = ComputerControlsLink(context: context)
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

@MainActor
private struct ComputerControlsLink: ComputerControlling {
    let context: ComputerPanelContext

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
        // SKY-1733: read the settings, the models and the plan of this chat.
        throw ComputerControlsError.notSent
    }

    func change(_ change: ComputerControlChange) async throws -> ComputerControlSettings {
        // SKY-1733: send the command of `change`.
        throw ComputerControlsError.notSent
    }

    func approve(_ plan: ComputerProposedPlan, mode: ComputerChatMode) async throws -> ComputerControlSettings {
        // SKY-1733: send the approval of the plan.
        throw ComputerControlsError.notSent
    }

    func revise(_ plan: ComputerProposedPlan, feedback: String) async throws -> ComputerControlSettings {
        // SKY-1733: send the feedback to the plan.
        throw ComputerControlsError.notSent
    }

    func allowForSession(_ request: ComputerChatApproval) async throws {
        // The chat then takes no second answer, and does not call this answer the one of another device.
        context.answeredHere.insert(request.id)
        do {
            // SKY-1733: send the approval for the session.
            throw ComputerControlsError.notSent
        } catch {
            context.answeredHere.remove(request.id)
            throw error
        }
    }
}
