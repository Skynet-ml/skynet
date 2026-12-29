#if canImport(UIKit)
import PhosphorSwift
import SwiftUI

extension View {
    /// Shows a sheet with a title and a close button. Its content scrolls, so no text is cut.
    public func skynetSheet(
        _ title: String,
        isPresented: Binding<Bool>,
        @ViewBuilder content: @escaping () -> some View
    ) -> some View {
        sheet(isPresented: isPresented) {
            SkynetSheet(title: title, content: content())
        }
        .closesForNewScreen(isPresented)
    }
}

private struct SkynetSheet<Content: View>: View {
    let title: String
    let content: Content
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                HStack(alignment: .top) {
                    SkynetText(title, style: TypeTokens.title)
                        .accessibilityAddTraits(.isHeader)
                        .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum, alignment: .leading)
                    SkynetButton(icon: .x, label: Localized.text("mobile.common.close")) { dismiss() }
                }
                content
            }
            .padding(SpacingTokens.lg)
        }
        .background(ColorTokens.background.color)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
}
#endif
