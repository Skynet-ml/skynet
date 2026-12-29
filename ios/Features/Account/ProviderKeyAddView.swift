import SkynetCore
import SkynetUI
import SwiftUI

/// Takes a new key. The key is only in the text field: it leaves the field with the send, when the app goes to
/// the background and when the page closes.
struct ProviderKeyAddView: View {
    let model: ProviderKeysModel
    @State private var form = ProviderKeyForm()
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                StepHeader(
                    title: Localized.text("mobile.provider_keys.add"),
                    text: Localized.text("mobile.provider_keys.intro"))
                providerField
                NamedField(title: Localized.text("mobile.provider_keys.label")) {
                    TextField("", text: $form.label)
                        .autocorrectionDisabled()
                        .submitLabel(.next)
                }
                NamedField(title: Localized.text("mobile.provider_keys.key")) {
                    // A secure field takes no copy and no keyboard of another app.
                    SecureField("", text: $form.secret.text)
                        // iOS offers no password to fill or to save for a one-time code.
                        .textContentType(.oneTimeCode)
                        .keyboardType(.asciiCapable)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .privacySensitive()
                        .submitLabel(.done)
                        .onSubmit { send() }
                        // A key reads from left to right in each language.
                        .environment(\.layoutDirection, .leftToRight)
                        .accessibilityIdentifier("provider-key-field")
                }
                if let failure = model.state.addFailure { StepFailure(textKey: failure.textKey) }
                SkynetButton(Localized.text("mobile.provider_keys.add")) { send() }
                    .disabled(!form.isComplete)
                SkynetButton(Localized.text("mobile.common.cancel"), kind: .plain) { dismiss() }
            }
            .padding(SpacingTokens.lg)
        }
        .scrollDismissesKeyboard(.interactively)
        .disabled(model.state.isAdding)
        .overlay { if model.state.isAdding { WorkingIndicator() } }
        .background(ColorTokens.background.color)
        // The answer tells if the key was saved, so the page waits for it.
        .interactiveDismissDisabled(model.state.isAdding)
        .hiddenInAppSwitcher()
        .onChange(of: scenePhase) { if scenePhase == .background { form.clearSecret() } }
        .onDisappear { form.clearSecret() }
    }

    private var providerField: some View {
        NamedField(title: Localized.text("mobile.provider_keys.provider")) {
            Picker(Localized.text("mobile.provider_keys.provider"), selection: $form.provider) {
                Text(verbatim: Localized.text("mobile.provider_keys.choose_provider")).tag(KeyProvider?.none)
                ForEach(KeyProvider.all) { Text(verbatim: $0.name).tag(KeyProvider?.some($0)) }
            }
            .pickerStyle(.menu)
            .labelsHidden()
            .tint(ColorTokens.text1.color)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func send() {
        guard let filled = form.take() else { return }
        Task { if await model.flow.add(filled) { dismiss() } }
    }
}

/// A control with its name above it, so the name stays visible while the person types.
private struct NamedField<Control: View>: View {
    let title: String
    @ViewBuilder let control: Control

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetText(title, style: TypeTokens.label).accessibilityHidden(true)
            control
                .skynetFont(TypeTokens.body)
                .foregroundStyle(ColorTokens.text1.color)
                .accessibilityLabel(title)
                .padding(SpacingTokens.md)
                .frame(minHeight: TouchTarget.minimum)
                .background(ColorTokens.muted.color, in: shape)
                .overlay(shape.stroke(ColorTokens.border.color))
        }
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: RadiusTokens.md) }
}

extension View {
    /// Covers the page when the app is not active, because iOS then takes the picture for the app switcher.
    /// Use it on each sheet too: a cover below a sheet does not hide it.
    func hiddenInAppSwitcher() -> some View { modifier(AppSwitcherCover()) }
}

private struct AppSwitcherCover: ViewModifier {
    @Environment(\.scenePhase) private var scenePhase

    func body(content: Content) -> some View {
        content.overlay {
            if scenePhase != .active {
                ColorTokens.background.color
                    .overlay { SkynetIcon(.lock, size: 40).foregroundStyle(ColorTokens.text3.color) }
                    .ignoresSafeArea()
                    // An animated cover can be half visible in the picture.
                    .transaction { $0.animation = nil }
            }
        }
    }
}
