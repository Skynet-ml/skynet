import Accessibility
import Observation
import SkynetCore
import SkynetUI
import SwiftUI

/// Lets SwiftUI follow a `RunRepeatModel`.
@MainActor @Observable
final class RunRepeatStore {
    private(set) var state: RunRepeatModel.State
    @ObservationIgnored let model: RunRepeatModel

    init(_ model: RunRepeatModel, consent: AIConsentPrompt? = nil) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
        if let consent {
            model.requireConsent = { await consent.requireConsent(wasRefused: $0) }
        }
    }
}

/// Restart and copy of the run on the page.
struct RunRepeatPart: View {
    let store: RunRepeatStore
    let status: RunStatus
    let isEnabled: Bool
    /// The run can have another state now.
    let onRunChanged: () -> Void
    let onCopied: (String) -> Void

    private var state: RunRepeatModel.State { store.state }
    private var model: RunRepeatModel { store.model }

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if let problem = state.problem {
                SkynetBanner(Localized.setup(problem.text), kind: .warning) { model.dismissProblem() }
            }
            Group {
                if state.isBusy {
                    SetupLoading()
                } else {
                    if RunRepeatModel.canRestart(status) {
                        SkynetButton(Localized.setup(RunRepeatModel.Prompt.restart.action), kind: .secondary) {
                            model.askRestart()
                        }
                    }
                    SkynetButton(Localized.setup("repeat.copy"), kind: .secondary) { Task { await model.copy() } }
                }
            }
            .disabled(!isEnabled)
        }
        .onChange(of: state.outcome) { _, outcome in
            switch outcome {
            case .restarted: onRunChanged()
            case .copied(let conversationID): onCopied(conversationID)
            case nil: break
            }
        }
        .onChange(of: state.problem) { _, problem in
            guard let problem else { return }
            AccessibilityNotification.Announcement(Localized.setup(problem.text)).post()
            if problem == .unconfirmed || problem == .stateChanged { onRunChanged() }
        }
        .confirmationDialog(
            Text(verbatim: state.prompt.map { Localized.setup($0.title) } ?? ""),
            isPresented: isAsking, titleVisibility: .visible, presenting: state.prompt
        ) { prompt in
            Button(role: .destructive) {
                Task { await model.confirm(prompt) }
            } label: {
                Text(verbatim: Localized.setup(prompt.action))
            }
            Button(role: .cancel) {
            } label: {
                Text(verbatim: Localized.text("mobile.common.cancel"))
            }
        } message: { prompt in
            Text(verbatim: Localized.setup(prompt.explanation))
        }
        .closesForNewScreen(isAsking)
    }

    private var isAsking: Binding<Bool> {
        let isShown = state.prompt != nil
        let onDismiss: @MainActor @Sendable () -> Void = { [model] in model.dismissPrompt() }
        return Binding(get: { isShown }, set: { if !$0 { onDismiss() } })
    }
}
