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

    /// A line, or a part of a very long line. SwiftUI measures a text in full, so a line of 1 MB stops the app.
    struct Row: Equatable, Sendable {
        /// The first line is 1.
        let line: Int
        /// False for the next parts of a line. They show no number.
        let isStart: Bool
        let pieces: [Piece]
    }

    /// The most unicode scalars in one row.
    nonisolated static let rowLength = 1000

    let code: ComputerFileCode
    /// They come first without colors. The colors do not change the number of rows.
    @State private var rows: [Row] = []

    var body: some View {
        Group {
            // The scroll view must have its rows when it appears, because it scrolls to a line then.
            if rows.isEmpty { Color.clear } else { text }
        }
        .task(id: code) {
            rows = []
            let plain = await Self.rows(of: code)
            if Task.isCancelled { return }
            rows = plain
            let colored = await Self.rows(of: code, pieces: Self.pieces(of: code))
            if !Task.isCancelled { rows = colored }
        }
    }

    private var text: some View {
        ScrollViewReader { reader in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(rows.indices, id: \.self) { index in
                        let row = rows[index]
                        HStack(alignment: .top) {
                            Text(verbatim: String(row.line))
                                .foregroundStyle(ColorTokens.text3.color)
                                .accessibilityHidden(true)
                                .opacity(row.isStart ? 1 : 0)
                            Text(Self.text(of: row))
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                        }
                        .background(row.line == code.shownLine ? Color.yellow.opacity(0.3) : Color.clear)
                    }
                }
                .padding(.horizontal)
            }
            .onAppear {
                if let line = code.shownLine, let index = rows.firstIndex(where: { $0.line == line }) {
                    reader.scrollTo(index, anchor: .center)
                }
            }
        }
        .skynetFont(TypeTokens.code)
        .multilineTextAlignment(.leading)
        .environment(\.layoutDirection, .leftToRight)
    }

    private static func text(of row: Row) -> AttributedString {
        row.pieces.reduce(into: AttributedString()) { result, part in
            var text = AttributedString(shown(part.text))
            text.swiftUI.foregroundColor = part.kind.color.color
            result += text
        }
    }

    /// Plain ASCII needs no direction mark, so a copy of it has no hidden character.
    static func shown(_ text: String) -> String {
        let spaced = text.replacing("\t", with: "    ")
        return spaced.utf8.allSatisfy { (0x20..<0x7F).contains($0) } ? spaced : ComputerText.path(spaced)
    }

    /// Splits only the lines that are too long for one row. The rows keep all the text. Not on the main actor:
    /// a file can have 1 MB.
    nonisolated static func rows(of code: ComputerFileCode, pieces: [[Piece]]? = nil) async -> [Row] {
        var rows: [Row] = []
        for (index, line) in code.lines.enumerated() {
            if Task.isCancelled { return [] }
            let pieces = pieces?[index] ?? [Piece(kind: .plain, text: line)]
            let lengths = rowLengths(of: line)
            guard lengths.count > 1 else {
                rows.append(Row(line: index + 1, isStart: true, pieces: pieces))
                continue
            }
            var parts = pieces.map { (kind: $0.kind, text: $0.text[...]) }[...]
            for (number, length) in lengths.enumerated() {
                var row: [Piece] = []
                var missing = length
                while missing > 0, let part = parts.first {
                    let end = part.text.utf8.index(part.text.startIndex, offsetBy: min(missing, part.text.utf8.count))
                    row.append(Piece(kind: part.kind, text: String(part.text[..<end])))
                    missing -= part.text.utf8.distance(from: part.text.startIndex, to: end)
                    parts[parts.startIndex].text = part.text[end...]
                    if end == part.text.endIndex { parts.removeFirst() }
                }
                rows.append(Row(line: index + 1, isStart: number == 0, pieces: row))
            }
        }
        return rows
    }

    /// The bytes of each row of a line.
    private nonisolated static func rowLengths(of line: String) -> [Int] {
        var lengths: [Int] = []
        var rest = line[...]
        while let end = rest.unicodeScalars.index(
            rest.startIndex, offsetBy: rowLength, limitedBy: rest.endIndex), end < rest.endIndex {
            // The last character can go on after the end, so it moves to the next row in full. One character can
            // also be longer than a row.
            let whole = rest[..<end].dropLast()
            let row = whole.isEmpty ? rest[..<end] : whole
            lengths.append(row.utf8.count)
            rest = rest[row.endIndex...]
        }
        return lengths + [rest.utf8.count]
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
