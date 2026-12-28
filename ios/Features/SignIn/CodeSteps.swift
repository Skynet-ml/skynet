import Accessibility
import SkynetCore
import SkynetUI
import SwiftUI

// The steps that sign-in and account deletion share.

/// Asks for the emailed code.
struct EmailCodeStep: View {
    let email: String
    let buttonTitle: String
    var buttonKind = SkynetButton.Kind.primary
    let submit: @MainActor (String) async -> Void
    let resend: @MainActor () async -> Void
    @State private var code = ""

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            StepHeader(
                title: Localized.text("mobile.signin.code_title"),
                text: Localized.text("mobile.signin.code_hint", email)
            )
            EntryField(Localized.text("mobile.signin.code_label"), text: $code, kind: .code) { send() }
            SkynetButton(buttonTitle, kind: buttonKind) { send() }
                .accessibilityIdentifier("submit-code")
            SkynetButton(Localized.text("mobile.signin.resend"), kind: .plain) { Task { await resend() } }
        }
    }

    private func send() { Task { await submit(code) } }
}

/// Asks for the code of the authenticator app, or for a recovery code.
struct SecondFactorStep: View {
    let submit: @MainActor (SecondFactor) async -> Void
    @State private var code = ""
    @State private var usesRecovery = false

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            StepHeader(
                title: Localized.text("mobile.signin.factor_title"),
                text: Localized.text(
                    usesRecovery ? "mobile.signin.factor_recovery_hint" : "mobile.signin.factor_app_hint")
            )
            EntryField(
                Localized.text("mobile.signin.factor_label"), text: $code, kind: usesRecovery ? .recovery : .code
            ) { send() }
            SkynetButton(Localized.text("mobile.signin.verify")) { send() }
            SkynetButton(
                Localized.text(usesRecovery ? "mobile.signin.use_app" : "mobile.signin.use_recovery"), kind: .plain
            ) {
                usesRecovery.toggle()
                code = ""
            }
        }
    }

    private func send() {
        let factor = usesRecovery ? SecondFactor.recovery(code) : .authenticator(code)
        Task { await submit(factor) }
    }
}

struct StepHeader: View {
    let title: String
    let text: String

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetText(title, style: TypeTokens.title).accessibilityAddTraits(.isHeader)
            SkynetText(text, color: ColorTokens.text2)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A failure below a form. VoiceOver reads it when it appears.
struct StepFailure: View {
    let text: String

    init(textKey: String) {
        text = Localized.text(textKey)
    }

    var body: some View {
        SkynetBanner(text, kind: .error)
            .onAppear { AccessibilityNotification.Announcement(text).post() }
            .onChange(of: text) { AccessibilityNotification.Announcement(text).post() }
    }
}

struct WorkingIndicator: View {
    var body: some View {
        ProgressView()
            .controlSize(.large)
            .accessibilityLabel(Localized.text("mobile.common.loading"))
    }
}

/// A text field with its name above it, so the name stays visible while the person types.
struct EntryField: View {
    enum Kind {
        case email, code, recovery
    }

    private let title: String
    @Binding private var text: String
    private let kind: Kind
    private let submit: () -> Void

    init(_ title: String, text: Binding<String>, kind: Kind, submit: @escaping () -> Void) {
        self.title = title
        _text = text
        self.kind = kind
        self.submit = submit
    }

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetText(title, style: TypeTokens.label).accessibilityHidden(true)
            TextField("", text: $text)
                .skynetFont(TypeTokens.body)
                .foregroundStyle(ColorTokens.text1.color)
                .keyboardType(keyboard)
                .textContentType(contentType)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.continue)
                .onSubmit(submit)
                // Emails and codes read from left to right in each language.
                .environment(\.layoutDirection, .leftToRight)
                .padding(SpacingTokens.md)
                .frame(minHeight: TouchTarget.minimum)
                .background(ColorTokens.muted.color, in: shape)
                .overlay(shape.stroke(ColorTokens.border.color))
                .accessibilityLabel(title)
        }
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: RadiusTokens.md) }

    private var keyboard: UIKeyboardType {
        switch kind {
        case .email: .emailAddress
        case .code: .numberPad
        case .recovery: .asciiCapable
        }
    }

    private var contentType: UITextContentType? {
        switch kind {
        case .email: .emailAddress
        case .code: .oneTimeCode
        case .recovery: nil
        }
    }
}
