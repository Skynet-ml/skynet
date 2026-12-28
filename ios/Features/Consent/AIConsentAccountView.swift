#if canImport(UIKit)
import SkynetUI
import SwiftUI

/// The row in the Account tab. It shows no value until the server answered.
struct AIConsentRow: View {
    let model: AIConsentModel
    let open: () -> Void

    var body: some View {
        SkynetListRow(Localized.text("mobile.consent.row"), value: value, icon: .shieldCheck, action: open)
            .accessibilityIdentifier("ai-consent")
            .task { await model.load() }
    }

    private var value: String? {
        switch model.status {
        case .unknown: nil
        case .accepted: Localized.text("mobile.consent.allowed")
        case .notAccepted, .updateRequired: Localized.text("mobile.consent.not_allowed")
        }
    }
}

/// Shows the text again, and gives the consent or takes it back.
struct AIConsentAccountView: View {
    let model: AIConsentModel
    @State var running: RunningWorkModel
    /// Opens a tab where the person can stop work that this screen cannot stop.
    let openTab: (AppSession.Tab) -> Void
    @State private var isTakenBack = false
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                AIConsentText()
                switch model.status {
                case .unknown:
                    if model.failure != nil {
                        SkynetButton(Localized.text("mobile.common.retry")) { Task { await model.load() } }
                    } else {
                        WorkingIndicator().frame(maxWidth: .infinity)
                    }
                case .accepted:
                    SkynetText(Localized.text("mobile.consent.take_back_note"), color: ColorTokens.text2)
                    SkynetButton(Localized.text("mobile.consent.take_back"), kind: .destructive) {
                        Task {
                            await model.withdraw()
                            isTakenBack = !model.isAccepted
                        }
                    }
                    .accessibilityIdentifier("take-back-ai")
                case .notAccepted:
                    if isTakenBack {
                        RunningWorkView(model: running) { openTab(.chat) }
                    }
                    SkynetButton(Localized.text("mobile.consent.allow")) {
                        Task {
                            await model.accept()
                            if model.isAccepted { isTakenBack = false }
                        }
                    }
                case .updateRequired:
                    if isTakenBack {
                        RunningWorkView(model: running) { openTab(.chat) }
                    }
                    SkynetText(Localized.text("mobile.consent.update"), color: ColorTokens.text2)
                }
                if let failure = model.failure { StepFailure(textKey: failure.textKey) }
                SkynetButton(Localized.text("mobile.common.close"), kind: .plain) { dismiss() }
            }
            .padding(SpacingTokens.lg)
        }
        .disabled(model.isSaving || running.isStopping)
        .overlay { if model.isSaving || running.isStopping { WorkingIndicator() } }
        .background(ColorTokens.background.color)
        .interactiveDismissDisabled(model.isSaving || running.isStopping)
        .task { await model.load() }
    }
}
#endif
