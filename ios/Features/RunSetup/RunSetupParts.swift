import SkynetCore
import SkynetUI
import SwiftUI
import UIKit

extension Localized {
    /// Reads a text of `mobile.run_setup.`.
    static func setup(_ name: String, _ argument: String? = nil) -> String {
        setup(RunSetupText(name, argument))
    }

    static func setup(_ text: RunSetupText) -> String {
        guard let argument = text.argument else { return Localized.text(text.key) }
        return Localized.text(text.key, argument)
    }

    static func money(cents: Int) -> String {
        (Decimal(cents) / 100).formatted(.currency(code: "USD").locale(locale))
    }

    /// Keeps a path, a branch or an id left to right inside any text.
    static func leftToRight(_ value: String) -> String { "\u{2066}\(value)\u{2069}" }
}

/// One text field in the look of the app: one line for a name or an amount, or more lines for a sentence.
struct SetupField: View {
    let label: String
    @Binding var text: String
    var keyboard = UIKeyboardType.default
    var isSentence = false

    var body: some View {
        TextField(
            text: $text, prompt: Text(verbatim: label).foregroundStyle(ColorTokens.text3.color),
            axis: isSentence ? .vertical : .horizontal
        ) {
            Text(verbatim: label)
        }
        .lineLimit(isSentence ? 3...8 : 1...1)
        .skynetFont(TypeTokens.body)
        .foregroundStyle(ColorTokens.text1.color)
        .keyboardType(keyboard)
        .textInputAutocapitalization(isSentence ? .sentences : .never)
        .autocorrectionDisabled(!isSentence)
        .padding(.horizontal, SpacingTokens.md)
        .padding(.vertical, SpacingTokens.sm)
        .frame(minHeight: TouchTarget.minimum)
        .background(ColorTokens.surface1.color, in: shape)
        .overlay(shape.stroke(ColorTokens.input.color))
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: RadiusTokens.md) }
}

/// One choice of a list. It shows and says which one is chosen.
struct SetupChoice: View {
    let title: String
    var detail: String?
    let isChosen: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: SpacingTokens.md) {
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(title)
                    if let detail { SkynetText(detail, style: TypeTokens.secondary, color: ColorTokens.text3) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if isChosen { SkynetIcon(.checkCircle, weight: .fill).foregroundStyle(ColorTokens.primary.color) }
            }
            .padding(.vertical, SpacingTokens.sm)
            .frame(minHeight: TouchTarget.minimum)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(isChosen ? [.isButton, .isSelected] : .isButton)
    }
}

/// A titled part of a screen.
struct SetupSection<Content: View>: View {
    let title: String
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetText(title, style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct SetupLoading: View {
    var text = Localized.text("mobile.common.loading")

    var body: some View {
        HStack(spacing: SpacingTokens.md) {
            ProgressView()
            SkynetText(text, style: TypeTokens.secondary, color: ColorTokens.text2)
        }
        .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
        .accessibilityElement(children: .combine)
    }
}
