#if canImport(UIKit)
import SwiftUI

/// The text of one paragraph, heading or table cell, in its own direction.
struct InlineTextView: View {
    private let text: InlineText
    private let style: TypeToken
    private let alignment: TextAlignment
    @ScaledMetric private var size: CGFloat

    init(_ text: InlineText, style: TypeToken = TypeTokens.body, alignment: TextAlignment = .leading) {
        self.text = text
        self.style = style
        self.alignment = alignment
        _size = ScaledMetric(wrappedValue: style.size, relativeTo: style.textStyle.textStyle)
    }

    var body: some View {
        Text(attributed)
            .foregroundStyle(ColorTokens.text1.color)
            .tint(ColorTokens.primary.color)
            .multilineTextAlignment(alignment)
            .fixedSize(horizontal: false, vertical: true)
            .environment(\.layoutDirection, text.direction.layoutDirection)
    }

    private var attributed: AttributedString {
        text.displayRuns.reduce(into: AttributedString()) { result, run in
            var piece = AttributedString(run.text)
            piece.link = run.link
            piece.swiftUI.font = font(run.style)
            if run.style.contains(.strikethrough) { piece.swiftUI.strikethroughStyle = .single }
            if run.style.contains(.code) { piece.swiftUI.backgroundColor = ColorTokens.muted.color }
            result += piece
        }
    }

    private func font(_ run: InlineText.Style) -> Font {
        let isCode = run.contains(.code)
        let token = TypeToken(
            faces: isCode ? FontTokens.mono : style.faces,
            size: style.size,
            // The code font has only the regular weight.
            weight: isCode ? .regular : run.contains(.bold) ? .bold : style.weight,
            textStyle: style.textStyle
        )
        return BrandFonts.font(token, size: isCode ? size * 0.9 : size, isItalic: run.contains(.italic))
    }
}

extension TextDirection {
    var layoutDirection: LayoutDirection { self == .rightToLeft ? .rightToLeft : .leftToRight }
}

extension View {
    /// Fills the width and starts at the side where the text starts.
    func contentDirection(_ direction: TextDirection) -> some View {
        frame(maxWidth: .infinity, alignment: .leading)
            .environment(\.layoutDirection, direction.layoutDirection)
    }
}
#endif
