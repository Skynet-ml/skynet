import SkynetCore
import SkynetUI
import SwiftUI

/// What the sheet of a step shows: the input and result of a call, a whole thought, or a summary.
struct ChatDetail: View {
    let store: ChatStore

    var body: some View {
        switch store.detailItem {
        case .step(_, .tool(let tool), _)?: ChatToolDetail(tool: tool)
        case .step(_, .thinking(_, let part), _)?: ChatLongText(text: part.text, isCode: false)
        case .row(let row, _)?:
            if case .compaction(let compaction) = row.content {
                ChatLongText(text: compaction.summary, isCode: false)
            }
        default: EmptyView()
        }
    }
}

private struct ChatToolDetail: View {
    let tool: ChatToolRow

    var body: some View {
        SkynetListRow(Localized.text("mobile.chat.detail.state"), value: Localized.text(tool.state.textKey))
        if !tool.input.isEmpty { part("mobile.chat.detail.input", tool.input) }
        if !tool.call.changes.isEmpty {
            // SKY-1743: a row opens the diff of its file. The diff view takes `change.diff`.
            section("mobile.chat.detail.files") {
                ForEach(Array(tool.call.changes.enumerated()), id: \.offset) { _, change in
                    SkynetText(chatLeftToRight(change.path), style: TypeTokens.secondary)
                }
            }
        }
        if !tool.result.isEmpty { part("mobile.chat.detail.result", tool.result) }
    }

    private func part(_ key: String, _ text: String) -> some View {
        section(key) { ChatLongText(text: text, isCode: true) }
    }

    private func section(_ key: String, @ViewBuilder content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetText(Localized.text(key), style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

private struct ChatLongText: View {
    let text: String
    let isCode: Bool

    var body: some View {
        let shown = ChatShownText(text)
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if isCode { SkynetCode(shown.text) } else { SkynetText(shown.text) }
            if shown.isCut {
                SkynetText(
                    Localized.text("mobile.chat.detail.cut"), style: TypeTokens.caption, color: ColorTokens.text2)
            }
        }
    }
}
