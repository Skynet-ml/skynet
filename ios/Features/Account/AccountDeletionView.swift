import SkynetCore
import SkynetUI
import SwiftUI

/// Deletes the account: what goes away, a fresh email code, the second factor, then the deletion.
struct AccountDeletionView: View {
    @State var model: AccountDeletionModel
    let openRuns: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                switch model.state.step {
                case .explain:
                    StepHeader(
                        title: Localized.text("mobile.delete_account.title"),
                        text: Localized.text("mobile.delete_account.explain"))
                    SkynetText(Localized.text("mobile.delete_account.kept"), color: ColorTokens.text2)
                    SkynetButton(Localized.text("mobile.delete_account.send_code"), kind: .destructive) {
                        Task { await model.sendCode() }
                    }
                    .accessibilityIdentifier("send-delete-code")
                case .code:
                    EmailCodeStep(
                        email: model.email,
                        buttonTitle: Localized.text("mobile.delete_account.confirm"),
                        buttonKind: .destructive,
                        submit: model.submitCode,
                        resend: model.sendCode
                    )
                case .secondFactor:
                    SecondFactorStep(submit: model.submitSecondFactor)
                case .deleted:
                    // The app shows the sign-in screen at once.
                    EmptyView()
                }
                if let failure = model.state.failure {
                    StepFailure(textKey: failure.textKey)
                    if failure.opensRuns {
                        SkynetButton(
                            Localized.text("mobile.delete_account.open_runs"), kind: .secondary, action: openRuns)
                    }
                }
                SkynetButton(Localized.text("mobile.common.cancel"), kind: .plain) { dismiss() }
            }
            .padding(SpacingTokens.lg)
        }
        .scrollDismissesKeyboard(.interactively)
        .disabled(model.isWorking)
        .overlay { if model.isWorking { WorkingIndicator() } }
        .background(ColorTokens.background.color)
        .interactiveDismissDisabled(model.isWorking)
        .closesForNewScreen(Binding(get: { !model.isWorking }, set: { if !$0 { dismiss() } }))
    }
}
