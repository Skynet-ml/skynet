#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

/// The content of a screen that has nothing to show yet.
public struct SkynetEmptyState: View {
    private let icon: Ph
    private let title: String
    private let message: String?
    private let actionTitle: String?
    private let action: () -> Void

    public init(
        icon: Ph,
        title: String,
        message: String? = nil,
        actionTitle: String? = nil,
        action: @escaping () -> Void = {}
    ) {
        self.icon = icon
        self.title = title
        self.message = message
        self.actionTitle = actionTitle
        self.action = action
    }

    public var body: some View {
        VStack(spacing: SpacingTokens.md) {
            SkynetIcon(icon, size: 40).foregroundStyle(ColorTokens.text3.color)
            SkynetText(title, style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
            if let message { SkynetText(message, style: TypeTokens.secondary, color: ColorTokens.text2) }
            if let actionTitle { SkynetButton(actionTitle, action: action) }
        }
        .multilineTextAlignment(.center)
        .padding(SpacingTokens.xl)
        .frame(maxWidth: .infinity)
    }
}
#endif
