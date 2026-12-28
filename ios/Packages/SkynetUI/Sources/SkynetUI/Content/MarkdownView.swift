#if canImport(UIKit)
import SwiftUI

/// A Markdown text. While it grows, only the last blocks draw again.
public struct MarkdownView: View {
    private let sections: [MarkdownDocument.Section]

    public init(_ document: MarkdownDocument) {
        sections = document.sections
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.md) {
            ForEach(sections) { SectionView(section: $0).equatable() }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .environment(\.openURL, ContentBrowser.action)
    }
}

/// One block of a Markdown text, for a list that has a row for each block.
public struct MarkdownBlockView: View, Equatable {
    private let block: MarkdownBlock

    public init(_ block: MarkdownBlock) {
        self.block = block
    }

    public var body: some View {
        BlockView(block: block)
            .frame(maxWidth: .infinity, alignment: .leading)
            .environment(\.openURL, ContentBrowser.action)
    }
}

private struct SectionView: View, Equatable {
    let section: MarkdownDocument.Section

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.md) {
            ForEach(section.blocks) { BlockView(block: $0).equatable() }
        }
    }
}

private struct BlockView: View, Equatable {
    let block: MarkdownBlock

    var body: some View {
        switch block.content {
        case .heading(let level, let text):
            InlineTextView(text, style: level == 1 ? TypeTokens.title : TypeTokens.heading)
                .contentDirection(text.direction)
                .accessibilityAddTraits(.isHeader)
        case .paragraph(let text):
            InlineTextView(text).contentDirection(text.direction)
        case .listItem(let item):
            ListItemView(item: item)
        case .quote(let blocks):
            BlocksView(blocks: blocks)
                .padding(.leading, SpacingTokens.md)
                .overlay(alignment: .leading) {
                    Rectangle().fill(ColorTokens.border.color).frame(width: 3).accessibilityHidden(true)
                }
                .contentDirection(blocks.direction)
        case .code(let code):
            CodeBlockView(code)
        case .table(let table):
            MarkdownTableView(table: table)
        case .rule:
            Divider().overlay(ColorTokens.border.color)
        }
    }
}

private struct BlocksView: View {
    let blocks: [MarkdownBlock]

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            ForEach(blocks) { BlockView(block: $0).equatable() }
        }
    }
}

private struct ListItemView: View {
    let item: MarkdownListItem

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: SpacingTokens.sm) {
            marker
            BlocksView(blocks: item.blocks).frame(maxWidth: .infinity, alignment: .leading)
        }
        .contentDirection(item.blocks.direction)
    }

    @ViewBuilder private var marker: some View {
        switch item.marker {
        case .bullet:
            SkynetText("•", color: ColorTokens.text2).accessibilityHidden(true)
        case .continued:
            SkynetText("•").hidden()
        case .number(let number):
            SkynetText("\(number).", color: ColorTokens.text2)
        case .task(let isDone):
            SkynetIcon(
                isDone ? .checkSquare : .square,
                label: Localized.text(isDone ? "mobile.content.task_done" : "mobile.content.task_open")
            )
            .foregroundStyle(ColorTokens.text2.color)
        }
    }
}
#endif
