#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

public struct SkynetButton: View {
    public enum Kind: Sendable {
        case primary, secondary, destructive, plain
    }

    private let title: String
    private let icon: Ph?
    private let kind: Kind
    private let showsTitle: Bool
    private let action: () -> Void

    public init(_ title: String, icon: Ph? = nil, kind: Kind = .primary, action: @escaping () -> Void) {
        self.title = title
        self.icon = icon
        self.kind = kind
        showsTitle = true
        self.action = action
    }

    /// A button that shows only an icon.
    ///
    /// - Parameter label: What VoiceOver reads. It also shows on a long press at large text sizes.
    public init(icon: Ph, label: String, kind: Kind = .plain, action: @escaping () -> Void) {
        title = label
        self.icon = icon
        self.kind = kind
        showsTitle = false
        self.action = action
    }

    public var body: some View {
        Button(action: action) {
            HStack(spacing: SpacingTokens.sm) {
                if let icon { SkynetIcon(icon) }
                if showsTitle { Text(verbatim: title).skynetFont(TypeTokens.label) }
            }
        }
        .buttonStyle(SkynetButtonStyle(kind: kind, isIconOnly: !showsTitle))
        .accessibilityLabel(title)
        .accessibilityShowsLargeContentViewer { Text(verbatim: title) }
    }
}

private struct SkynetButtonStyle: ButtonStyle {
    let kind: SkynetButton.Kind
    let isIconOnly: Bool
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .multilineTextAlignment(.center)
            .padding(.horizontal, CGFloat(isIconOnly || kind == .plain ? 0 : SpacingTokens.lg))
            .padding(.vertical, SpacingTokens.sm)
            .touchTarget()
            .foregroundStyle(foreground.color)
            .background(fill?.color ?? .clear, in: RoundedRectangle(cornerRadius: RadiusTokens.md))
            .opacity(!isEnabled ? 0.5 : configuration.isPressed ? 0.8 : 1)
            .scaleEffect(configuration.isPressed && !reduceMotion ? 0.97 : 1)
            .animation(reduceMotion ? nil : .easeOut(duration: 0.075), value: configuration.isPressed)
    }

    private var foreground: ColorToken {
        switch kind {
        case .primary, .destructive: ColorTokens.onInkFill
        case .secondary: ColorTokens.secondaryForeground
        case .plain: isIconOnly ? ColorTokens.text2 : ColorTokens.primary
        }
    }

    private var fill: ColorToken? {
        switch kind {
        case .primary: ColorTokens.inkFill
        case .secondary: ColorTokens.secondary
        case .destructive: ColorTokens.destructive
        case .plain: nil
        }
    }
}
#endif
