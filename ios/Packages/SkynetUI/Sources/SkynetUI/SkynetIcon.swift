#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

/// A Phosphor icon that grows with the text and turns around in a right-to-left language.
public struct SkynetIcon: View {
    private let icon: Ph
    private let weight: Ph.IconWeight
    private let label: String?
    @ScaledMetric private var size: CGFloat

    /// - Parameter label: What VoiceOver reads. Leave it out when text beside the icon says the same.
    public init(_ icon: Ph, weight: Ph.IconWeight = .regular, size: CGFloat = 20, label: String? = nil) {
        self.icon = icon
        self.weight = weight
        self.label = label
        _size = ScaledMetric(wrappedValue: size, relativeTo: .body)
    }

    public var body: some View {
        icon.weight(weight)
            .frame(width: size, height: size)
            .flipsForRightToLeftLayoutDirection(IconDirection.mirrors(icon.rawValue))
            .accessibilityLabel(label ?? "")
            .accessibilityHidden(label == nil)
    }
}
#endif
