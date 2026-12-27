#if canImport(UIKit)
import SwiftUI

/// A table that scrolls to the side. A cell gets more lines and is never cut, also at the largest text size.
struct MarkdownTableView: View {
    let table: MarkdownTable
    @ScaledMetric private var widestCell: CGFloat = 240

    var body: some View {
        ScrollView(.horizontal) {
            Grid(alignment: .topLeading, horizontalSpacing: SpacingTokens.lg, verticalSpacing: SpacingTokens.sm) {
                // The next part of a table with a very long header has no header.
                if table.header.contains(where: { !$0.runs.isEmpty }) {
                    GridRow {
                        ForEach(table.header.indices, id: \.self) { column in
                            cell(table.header[column], column: column, style: TypeTokens.label)
                                .accessibilityAddTraits(.isHeader)
                            }
                    }
                }
                ForEach(table.rows.indices, id: \.self) { row in
                    Divider().gridCellUnsizedAxes(.horizontal)
                    GridRow {
                        ForEach(table.rows[row].indices, id: \.self) { column in
                            cell(table.rows[row][column], column: column, style: TypeTokens.body)
                        }
                    }
                }
            }
            .padding(.vertical, SpacingTokens.sm)
        }
        .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .contentDirection(table.direction)
    }

    private func cell(_ text: InlineText, column: Int, style: TypeToken) -> some View {
        WidthLimit(width: widestCell) {
            InlineTextView(text, style: style, alignment: lineAlignment(column, in: text.direction))
        }
        .gridColumnAlignment(columnAlignment(column))
    }

    private func columnAlignment(_ column: Int) -> HorizontalAlignment {
        switch table.side(column) {
        case .center: .center
        case .left: table.direction == .leftToRight ? .leading : .trailing
        case .right: table.direction == .leftToRight ? .trailing : .leading
        }
    }

    /// The lines of a cell go to the side of its column, also when the cell has another direction.
    private func lineAlignment(_ column: Int, in direction: TextDirection) -> TextAlignment {
        switch table.side(column) {
        case .center: .center
        case .left: direction == .leftToRight ? .leading : .trailing
        case .right: direction == .leftToRight ? .trailing : .leading
        }
    }
}

/// Gives the content its own width, but not more than a limit. A frame with a maximum width
/// cannot do it: in a horizontal scroll view it gives the text one long line and cuts it.
private struct WidthLimit: Layout {
    let width: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let content = subviews.first else { return .zero }
        let size = content.sizeThatFits(.unspecified)
        return size.width <= width ? size : content.sizeThatFits(ProposedViewSize(width: width, height: nil))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, proposal: ProposedViewSize(width: bounds.width, height: bounds.height))
    }
}
#endif
