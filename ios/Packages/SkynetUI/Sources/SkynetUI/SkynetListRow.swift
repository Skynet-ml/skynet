#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

/// One row of a list. With an action, the full row is a button and shows where it leads.
public struct SkynetListRow: View {
    private let title: String
    private let detail: String?
    private let value: String?
    private let icon: Ph?
    private let action: (() -> Void)?
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    public init(
        _ title: String,
        detail: String? = nil,
        value: String? = nil,
        icon: Ph? = nil,
        action: (() -> Void)? = nil
    ) {
        self.title = title
        self.detail = detail
        self.value = value
        self.icon = icon
        self.action = action
    }

    public var body: some View {
        if let action {
            Button(action: action) { row }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
        } else {
            row.accessibilityElement(children: .combine)
        }
    }

    private var row: some View {
        HStack(spacing: SpacingTokens.md) {
            if let icon { SkynetIcon(icon).foregroundStyle(ColorTokens.text2.color) }
            // Side by side, a very large title and value leave no room for each other.
            let layout = dynamicTypeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: SpacingTokens.xs))
                : AnyLayout(HStackLayout(spacing: SpacingTokens.md))
            layout {
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(title)
                    if let detail { SkynetText(detail, style: TypeTokens.secondary, color: ColorTokens.text3) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if let value { SkynetText(value, style: TypeTokens.secondary, color: ColorTokens.text3) }
            }
            if action != nil { SkynetIcon(.caretRight, size: 16).foregroundStyle(ColorTokens.text3.color) }
        }
        .padding(.vertical, SpacingTokens.sm)
        .touchTarget()
    }
}
#endif
