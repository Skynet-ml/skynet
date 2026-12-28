#if canImport(SwiftUI) && canImport(UIKit)
import SkynetUI
import SwiftUI

/// The lines of a file with their numbers and colors, always left to right.
struct ComputerFileText: View {
    /// A part of a line in one color.
    struct Piece: Equatable, Sendable {
        let kind: CodeToken.Kind
        let text: String
    }

    let code: ComputerFileCode
    /// The colors of each line. The lines show without colors until these are ready.
    @State private var pieces: [[Piece]] = []

    var body: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(code.lines.indices, id: \.self) { index in
                        HStack(alignment: .top) {
                            Text(verbatim: String(index + 1))
                                .foregroundStyle(ColorTokens.text3.color)
                                .accessibilityHidden(true)
                            Text(line(index))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                        .background(index + 1 == code.shownLine ? Color.yellow.opacity(0.3) : Color.clear)
                    }
                }
                .padding(.horizontal)
            }
            .onAppear {
                if let line = code.shownLine { reader.scrollTo(line - 1, anchor: .center) }
            }
        }
        .skynetFont(TypeTokens.code)
        .multilineTextAlignment(.leading)
        .environment(\.layoutDirection, .leftToRight)
        .task(id: code) {
            pieces = []
            let read = await Self.pieces(of: code)
            if !Task.isCancelled { pieces = read }
        }
    }

    private func line(_ index: Int) -> AttributedString {
        let parts = pieces.indices.contains(index) ? pieces[index] : [Piece(kind: .plain, text: code.lines[index])]
        return parts.reduce(into: AttributedString()) { result, part in
            var text = AttributedString(Self.shown(part.text))
            text.swiftUI.foregroundColor = part.kind.color.color
            result += text
        }
    }

    /// Plain ASCII needs no direction mark, so a copy of it has no hidden character.
    static func shown(_ text: String) -> String {
        let spaced = text.replacing("\t", with: "    ")
        return spaced.utf8.allSatisfy { (0x20..<0x7F).contains($0) } ? spaced : ComputerText.path(spaced)
    }

    /// Not on the main actor: a file can have 1 MB.
    nonisolated static func pieces(of code: ComputerFileCode) async -> [[Piece]] {
        var highlighter = CodeHighlighter(language: code.language)
        var result: [[Piece]] = []
        for line in code.lines {
            if Task.isCancelled { return [] }
            // The highlighter needs the line end to close a comment or a string of one line.
            var pieces = highlighter.tokens(in: line + "\n").map { Piece(kind: $0.kind, text: $0.text) }
            if let last = pieces.popLast(), last.text != "\n" {
                pieces.append(Piece(kind: last.kind, text: String(last.text.dropLast())))
            }
            result.append(pieces)
        }
        return result
    }
}

/// A Markdown file. The blocks of SkynetUI load no picture.
struct ComputerFileMarkdown: View {
    let text: String
    @State private var blocks: [MarkdownBlock] = []

    var body: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: SpacingTokens.md) {
                ForEach(blocks) { MarkdownBlockView($0) }
            }
            .padding()
        }
        .textSelection(.enabled)
        .task(id: text) {
            let read = await Self.blocks(of: text)
            if !Task.isCancelled { blocks = read }
        }
    }

    /// Not on the main actor: a file can have 1 MB.
    private nonisolated static func blocks(of text: String) async -> [MarkdownBlock] {
        MarkdownDocument(text).blocks
    }
}
#endif
