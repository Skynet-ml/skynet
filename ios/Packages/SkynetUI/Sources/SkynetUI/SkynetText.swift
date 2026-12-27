#if canImport(UIKit)
import SwiftUI

/// Text in a style of the design. It wraps at every text size.
public struct SkynetText: View {
    private let text: String
    private let style: TypeToken
    private let color: ColorToken

    public init(_ text: String, style: TypeToken = TypeTokens.body, color: ColorToken = ColorTokens.text1) {
        self.text = text
        self.style = style
        self.color = color
    }

    public var body: some View {
        Text(verbatim: text)
            .skynetFont(style)
            .foregroundStyle(color.color)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// Code. It stays left to right in every language.
public struct SkynetCode: View {
    private let code: String

    public init(_ code: String) {
        self.code = code
    }

    public var body: some View {
        ScrollView(.horizontal) {
            Text(verbatim: code)
                .skynetFont(TypeTokens.code)
                .foregroundStyle(ColorTokens.codeText.color)
                .padding(SpacingTokens.md)
        }
        .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.lg))
        .environment(\.layoutDirection, .leftToRight)
    }
}
#endif
