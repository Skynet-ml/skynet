import SkynetCore
import SkynetUI
import SwiftUI

/// Signs in with an email code. A new email makes a new account, so the terms are always on the first step.
struct SignInView: View {
    @Bindable var model: SignInModel
    let notice: AppModel.Notice?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                if model.state.step == .email, let notice { SkynetBanner(Localized.text(notice.textKey)) }
                switch model.state.step {
                case .email, .signedIn:
                    emailStep
                case .code:
                    EmailCodeStep(
                        email: model.state.email,
                        buttonTitle: Localized.text("mobile.signin.submit"),
                        submit: model.submitCode,
                        resend: model.resendCode
                    )
                    changeEmail
                case .secondFactor:
                    SecondFactorStep(submit: model.submitSecondFactor)
                    changeEmail
                }
                if let failure = model.state.failure {
                    StepFailure(textKey: failure.textKey)
                }
                #if DEVELOPMENT
                if model.state.step == .email { DevelopmentMenu() }
                #endif
            }
            .padding(SpacingTokens.lg)
        }
        .scrollDismissesKeyboard(.interactively)
        .disabled(model.isWorking)
        .overlay { if model.isWorking { WorkingIndicator() } }
    }

    @ViewBuilder private var emailStep: some View {
        StepHeader(title: Localized.text("mobile.signin.title"), text: Localized.text("mobile.signin.intro"))
        EntryField(Localized.text("mobile.signin.email"), text: $model.email, kind: .email) {
            Task { await model.submitEmail() }
        }
        SkynetButton(Localized.text("mobile.signin.continue")) { Task { await model.submitEmail() } }
            .accessibilityIdentifier("submit-email")
        SkynetText(Localized.text("mobile.signin.legal"), style: TypeTokens.secondary, color: ColorTokens.text2)
        LegalLinks()
    }

    private var changeEmail: some View {
        SkynetButton(Localized.text("mobile.signin.change_email"), kind: .plain) {
            Task { await model.changeEmail() }
        }
    }
}

/// The two public pages of the website. They open in the browser.
struct LegalLinks: View {
    @Environment(\.openURL) private var openURL

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SkynetListRow(Localized.text("mobile.legal.terms"), icon: .fileText) { openURL(WebPage.terms) }
            SkynetListRow(Localized.text("mobile.legal.privacy"), icon: .shieldCheck) { openURL(WebPage.privacy) }
        }
    }
}

enum WebPage {
    static let terms = URL(string: "https://skynetml.com/terms")!
    static let privacy = URL(string: "https://skynetml.com/privacy")!
}
