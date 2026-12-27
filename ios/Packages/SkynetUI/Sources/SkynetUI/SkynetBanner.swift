#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

/// A message in the page, with an optional action and a close button.
public struct SkynetBanner: View {
    private let kind: BannerKind
    private let message: String
    private let actionTitle: String?
    private let action: (() -> Void)?
    private let onClose: (() -> Void)?

    public init(_ message: String, kind: BannerKind = .info, onClose: (() -> Void)? = nil) {
        self.message = message
        self.kind = kind
        self.onClose = onClose
        actionTitle = nil
        action = nil
    }

    public init(
        _ message: String,
        kind: BannerKind = .info,
        actionTitle: String,
        onClose: (() -> Void)? = nil,
        action: @escaping () -> Void
    ) {
        self.message = message
        self.kind = kind
        self.onClose = onClose
        self.actionTitle = actionTitle
        self.action = action
    }

    public var body: some View {
        HStack(alignment: .top, spacing: SpacingTokens.sm) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .top, spacing: SpacingTokens.sm) {
                    SkynetIcon(icon, weight: .fill, label: Localized.text(kind.spokenKey))
                        .foregroundStyle(kind.colors.accent.color)
                    SkynetText(message, style: TypeTokens.secondary)
                }
                .padding(.vertical, SpacingTokens.md)
                .accessibilityElement(children: .combine)
                if let actionTitle, let action { SkynetButton(actionTitle, kind: .plain, action: action) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if let onClose {
                SkynetButton(icon: .x, label: Localized.text("mobile.common.close"), action: onClose)
            }
        }
        .padding(.horizontal, SpacingTokens.md)
        .background(kind.colors.fill.color, in: shape)
        .overlay(shape.stroke(kind.colors.border.color))
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: RadiusTokens.lg) }

    private var icon: Ph {
        switch kind {
        case .info: .info
        case .success: .checkCircle
        case .warning: .warning
        case .error: .warningCircle
        }
    }
}
#endif
