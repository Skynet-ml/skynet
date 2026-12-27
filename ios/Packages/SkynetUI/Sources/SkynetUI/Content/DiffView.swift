#if canImport(UIKit)
import SwiftUI

/// The files of a unified diff, read-only. A large file opens part by part.
public struct DiffView: View {
    private let files: [DiffFile]

    public init(_ diff: UnifiedDiff) {
        files = diff.files
    }

    public var body: some View {
        LazyVStack(alignment: .leading, spacing: SpacingTokens.lg) {
            ForEach(files.indices, id: \.self) { DiffFileView(files[$0]) }
        }
    }
}

public struct DiffFileView: View {
    private let file: DiffFile
    @State private var pages = 1

    public init(_ file: DiffFile) {
        self.file = file
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            header
            if file.isBinary {
                SkynetText(Localized.text("mobile.content.diff.binary"), style: TypeTokens.secondary, color: ColorTokens.text2)
            }
            if !file.rows.isEmpty { rows }
            if pages < file.pageCount {
                SkynetButton(Localized.text("mobile.content.show_more"), kind: .secondary) { pages += 1 }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            Text(verbatim: file.path)
                .skynetFont(TypeTokens.code)
                .foregroundStyle(ColorTokens.text1.color)
                .fixedSize(horizontal: false, vertical: true)
                .contentDirection(.leftToRight)
                .accessibilityAddTraits(.isHeader)
            if let status { SkynetText(status, style: TypeTokens.caption, color: ColorTokens.text2) }
            if !file.rows.isEmpty {
                HStack(spacing: SpacingTokens.sm) {
                    SkynetText("+\(file.addedCount)", style: TypeTokens.caption, color: ColorTokens.text2)
                    SkynetText("−\(file.deletedCount)", style: TypeTokens.caption, color: ColorTokens.text2)
                }
                .environment(\.layoutDirection, .leftToRight)
                .accessibilityElement()
                .accessibilityLabel(Localized.text(
                    "mobile.content.diff.counts", String(file.addedCount), String(file.deletedCount)
                ))
            }
        }
    }

    private var status: String? {
        switch file.status {
        case .added: Localized.text("mobile.content.diff.added")
        case .deleted: Localized.text("mobile.content.diff.deleted")
        case .renamed: Localized.text("mobile.content.diff.renamed", file.oldPath ?? "")
        case .copied: Localized.text("mobile.content.diff.copied", file.oldPath ?? "")
        case .modified: nil
        }
    }

    private var rows: some View {
        ScrollView(.horizontal) {
            EqualWidthRows {
                ForEach(0..<min(pages, file.pageCount), id: \.self) { page in
                    DiffPageView(rows: file.page(page), numberWidth: file.numberWidth)
                }
            }
            .padding(.vertical, SpacingTokens.sm)
        }
        .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.lg))
        .environment(\.layoutDirection, .leftToRight)
    }
}

private struct DiffPageView: View, Equatable {
    let rows: ArraySlice<DiffFile.Row>
    let numberWidth: Int

    var body: some View {
        ForEach(rows.indices, id: \.self) { index in
            switch rows[index] {
            case .hunk(let hunk):
                Text(verbatim: TextDirection.leftToRight(hunk.text))
                    .skynetFont(TypeTokens.code)
                    .foregroundStyle(ColorTokens.text3.color)
                    .padding(.horizontal, SpacingTokens.md)
                    .padding(.vertical, SpacingTokens.xs)
            case .line(let line):
                DiffLineView(line: line, numberWidth: numberWidth)
            }
        }
    }
}

private struct DiffLineView: View {
    let line: DiffLine
    let numberWidth: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline, spacing: SpacingTokens.sm) {
                Text(verbatim: line.gutter(numberWidth: numberWidth)).foregroundStyle(ColorTokens.text3.color)
                Text(verbatim: line.shownText).foregroundStyle(ColorTokens.codeText.color)
            }
            .skynetFont(TypeTokens.code)
            .fixedSize()
            .accessibilityElement()
            .accessibilityLabel(spoken)
            if line.isWithoutLineEnd {
                SkynetText(
                    Localized.text("mobile.content.diff.no_line_end"), style: TypeTokens.caption, color: ColorTokens.text3
                )
            }
        }
        .padding(.horizontal, SpacingTokens.md)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint)
    }

    private var tint: Color {
        switch line.kind {
        case .context: .clear
        case .added: ColorTokens.diffAdded.color.opacity(0.12)
        case .deleted: ColorTokens.diffRemoved.color.opacity(0.12)
        }
    }

    /// The color and the sign say the same as these words.
    private var spoken: String {
        switch line.kind {
        case .context: line.shownText
        case .added: Localized.text("mobile.content.diff.added_line", String(line.newNumber ?? 0), line.shownText)
        case .deleted: Localized.text("mobile.content.diff.deleted_line", String(line.oldNumber ?? 0), line.shownText)
        }
    }
}

/// Rows of one width, so the color of each line goes to the same end. A stack in a
/// horizontal scroll view gives each row only its own width.
private struct EqualWidthRows: Layout {
    func makeCache(subviews: Subviews) -> [CGSize] {
        subviews.map { $0.sizeThatFits(.unspecified) }
    }

    func updateCache(_ cache: inout [CGSize], subviews: Subviews) {
        cache = makeCache(subviews: subviews)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout [CGSize]) -> CGSize {
        CGSize(width: cache.map(\.width).max() ?? 0, height: cache.map(\.height).reduce(0, +))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout [CGSize]) {
        var y = bounds.minY
        for (subview, size) in zip(subviews, cache) {
            subview.place(
                at: CGPoint(x: bounds.minX, y: y), proposal: ProposedViewSize(width: bounds.width, height: size.height)
            )
            y += size.height
        }
    }
}
#endif
