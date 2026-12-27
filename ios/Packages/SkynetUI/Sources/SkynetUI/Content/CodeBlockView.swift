#if canImport(UIKit)
import Accessibility
import SwiftUI

/// A code block with colors and a copy button. It is always left to right and scrolls to the side.
///
/// A formula and a block that the app cannot draw, such as Mermaid, show their source here.
public struct CodeBlockView: View {
    /// About 64 KB. More text at one time makes the scroll slow.
    private static let chunksPerPart = 16

    private let code: CodeText
    @State private var parts = 1
    @State private var cache = CodeTokenCache()

    public init(_ code: CodeText) {
        self.code = code
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                SkynetText(title, style: TypeTokens.caption, color: ColorTokens.text3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                CopyCodeButton(code: code)
            }
            .padding(.leading, SpacingTokens.md)
            ScrollView(.horizontal) {
                VStack(alignment: .leading, spacing: 0) {
                    let shown = cache.tokens(for: code.chunks.prefix(shownChunks), language: code.language)
                    ForEach(shown.indices, id: \.self) { CodeChunkView(tokens: shown[$0]).equatable() }
                }
                .padding([.horizontal, .bottom], SpacingTokens.md)
            }
            if shownChunks < code.chunks.count {
                SkynetButton(Localized.text("mobile.content.show_more"), kind: .plain) { parts += 1 }
                    .padding(.horizontal, SpacingTokens.md)
            }
        }
        .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.lg))
        .environment(\.layoutDirection, .leftToRight)
    }

    private var shownChunks: Int { parts * Self.chunksPerPart }

    private var title: String {
        if code.isMath { return Localized.text("mobile.content.formula") }
        return code.language.isEmpty ? Localized.text("mobile.content.code") : code.language
    }
}

private struct CopyCodeButton: View {
    let code: CodeText
    @State private var copies = 0
    @State private var isCopied = false

    var body: some View {
        SkynetButton(
            icon: isCopied ? .check : .copy,
            label: Localized.text(isCopied ? "clipboard.copied_short" : "mobile.content.copy_code")
        ) {
            UIPasteboard.general.string = code.text
            isCopied = true
            copies += 1
            AccessibilityNotification.Announcement(Localized.text("clipboard.copied_short")).post()
        }
        .task(id: copies) {
            guard isCopied, (try? await Task.sleep(for: .seconds(2))) != nil else { return }
            isCopied = false
        }
    }
}

private struct CodeChunkView: View, Equatable {
    let tokens: [CodeToken]

    var body: some View {
        Text(attributed)
            .skynetFont(TypeTokens.code)
            .fixedSize()
    }

    private var attributed: AttributedString {
        tokens.reduce(into: AttributedString()) { result, token in
            var piece = AttributedString(token.text)
            piece.swiftUI.foregroundColor = token.kind.color.color
            result += piece
        }
    }
}

extension CodeToken.Kind {
    var color: ColorToken {
        switch self {
        case .plain: ColorTokens.codeText
        case .keyword: ColorTokens.codeKeyword
        case .type: ColorTokens.codeType
        case .function: ColorTokens.codeFunction
        case .property: ColorTokens.codeAccent
        case .number: ColorTokens.codeNumber
        case .string: ColorTokens.codeString
        case .comment: ColorTokens.codeComment
        case .inserted: ColorTokens.diffAdded
        case .deleted: ColorTokens.diffRemoved
        }
    }
}
#endif
