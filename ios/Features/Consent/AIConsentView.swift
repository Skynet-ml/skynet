#if canImport(UIKit)
import SkynetUI
import SwiftUI

/// What is sent, and to whom. The prompt and the Account tab show the same text.
struct AIConsentText: View {
    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            StepHeader(
                title: Localized.text("mobile.consent.title"), text: Localized.text("mobile.consent.intro"))
            part("mobile.consent.sent_title", ["mobile.consent.sent"])
            part("mobile.consent.receivers_title", ["mobile.consent.receivers", "mobile.consent.own_key"])
            DisclosureGroup {
                VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                    secondary(Localized.text("mobile.consent.providers_cloud", list(AIConsentProviders.cloud)))
                    secondary(Localized.text("mobile.consent.providers_own", list(AIConsentProviders.ownKey)))
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            } label: {
                SkynetText(Localized.text("mobile.consent.providers_title"), style: TypeTokens.label)
                    .frame(minHeight: TouchTarget.minimum)
            }
            part("mobile.consent.computer_title", ["mobile.consent.computer", "mobile.consent.computer_balance"])
            LegalLinks()
        }
    }

    private func part(_ title: String, _ texts: [String]) -> some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetText(Localized.text(title), style: TypeTokens.label).accessibilityAddTraits(.isHeader)
            ForEach(texts, id: \.self) { secondary(Localized.text($0)) }
        }
    }

    private func secondary(_ text: String) -> some View { SkynetText(text, color: ColorTokens.text2) }

    private func list(_ names: [String]) -> String {
        AIConsentProviders.text(names, locale: Localized.locale)
    }
}

/// The sheet of `AIConsentPrompt`.
private struct AIConsentSheet: View {
    let prompt: AIConsentPrompt

    var body: some View {
        let model = prompt.model
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                switch model.status {
                case .unknown:
                    if model.failure == nil {
                        WorkingIndicator().frame(maxWidth: .infinity)
                    } else {
                        SkynetButton(Localized.text("mobile.common.retry")) { Task { await prompt.retry() } }
                    }
                case .updateRequired:
                    StepHeader(
                        title: Localized.text("mobile.update.title"), text: Localized.text("mobile.consent.update"))
                case .accepted, .notAccepted:
                    AIConsentText()
                    SkynetText(Localized.text("mobile.consent.choice"), color: ColorTokens.text2)
                    SkynetButton(Localized.text("mobile.consent.allow")) { Task { await prompt.allow() } }
                        .accessibilityIdentifier("allow-ai")
                }
                if let failure = model.failure { StepFailure(textKey: failure.textKey) }
                SkynetButton(Localized.text("mobile.consent.not_now"), kind: .secondary) { prompt.notNow() }
                    .accessibilityIdentifier("not-now-ai")
            }
            .padding(SpacingTokens.lg)
        }
        .disabled(model.isSaving)
        .overlay { if model.isSaving { WorkingIndicator() } }
        .background(ColorTokens.background.color)
        .interactiveDismissDisabled(model.isSaving)
        // The first load can end without a state, when a choice in another place overlaps it.
        .task { if model.status == .unknown, model.failure == nil { await prompt.retry() } }
    }
}

extension View {
    /// Shows the consent sheet of this screen. Put it on the view that calls `requireConsent()`.
    func aiConsentSheet(_ prompt: AIConsentPrompt) -> some View {
        let isPresented = Binding(get: { prompt.isPresented }, set: { if !$0 { prompt.notNow() } })
        return sheet(isPresented: isPresented) { AIConsentSheet(prompt: prompt) }
            .closesForNewScreen(isPresented)
            .onDisappear { prompt.end() }
    }
}
#endif
