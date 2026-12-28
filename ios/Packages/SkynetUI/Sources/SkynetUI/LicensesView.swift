#if canImport(UIKit)
import SwiftUI

/// The licenses of the fonts, icons and libraries. Their terms require the app to show them.
public struct LicensesView: View {
    // The files of ios/App/Resources/Licenses.
    private static let names = ["Geist", "Heebo", "Onest", "Phosphor", "Sentry", "swift-cmark", "SwiftTerm"]

    public init() {}

    public var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: SpacingTokens.lg) {
                SkynetText(Localized.text("mobile.licenses.title"), style: TypeTokens.title)
                    .accessibilityAddTraits(.isHeader)
                SkynetText(Localized.text("mobile.licenses.intro"), color: ColorTokens.text2)
                ForEach(Self.names, id: \.self) { name in
                    VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                        SkynetText(name, style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
                        SkynetText(Self.text(name), style: TypeTokens.caption, color: ColorTokens.text2)
                    }
                    // The license texts are English.
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .environment(\.layoutDirection, .leftToRight)
                }
            }
            .padding(SpacingTokens.lg)
        }
        .background(ColorTokens.background.color)
    }

    private static func text(_ name: String) -> String {
        guard let url = Bundle.main.url(forResource: name, withExtension: "txt") else { return "" }
        return (try? String(contentsOf: url, encoding: .utf8)) ?? ""
    }
}
#endif
