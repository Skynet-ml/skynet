import SkynetCore
import SkynetUI
import SwiftUI

/// What the sheet of a step shows: the input and result of a call, a whole thought, or a summary.
struct ChatDetail: View {
    let store: ChatStore

    var body: some View {
        switch store.detailItem {
        case .step(_, .tool(let tool), _)?: ChatToolDetail(tool: tool)
        case .step(_, .thinking(_, let part), _)?: ChatLongText(text: part.text)
        case .row(let row, _)?:
            if case .compaction(let compaction) = row.content { ChatLongText(text: compaction.summary) }
        default: EmptyView()
        }
    }
}

private struct ChatToolDetail: View {
    let tool: ChatToolRow

    var body: some View {
        SkynetListRow(Localized.text("mobile.chat.detail.state"), value: Localized.text(tool.state.textKey))
        if !tool.input.isEmpty {
            section("mobile.chat.detail.input") { ChatCode(text: tool.input, language: "json") }
        }
        if !tool.call.changes.isEmpty {
            section("mobile.chat.detail.files") {
                ForEach(Array(tool.call.changes.enumerated()), id: \.offset) { ChatChangedFile(change: $0.element) }
            }
        }
        let result = tool.result
        if !result.isEmpty {
            section("mobile.chat.detail.result") { ChatCode(text: result, language: tool.resultLanguage) }
        }
    }

    private func section(_ key: String, @ViewBuilder content: () -> some View) -> some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetText(Localized.text(key), style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// The sheet of a call that runs updates with each event of the turn. Each of the next views holds only values,
// so SwiftUI skips it, with its parser, while they are the same.

private struct ChatCode: View {
    let text: String
    let language: String

    var body: some View { CodeBlockView(CodeText(language: language, text: text)) }
}

private struct ChatChangedFile: View {
    let change: ChatFileChange

    var body: some View {
        let patch = ChatPatch(change)
        let files = UnifiedDiff(patch.unified).files
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            ForEach(files.indices, id: \.self) { DiffFileView(files[$0]) }
            if let raw = patch.raw { CodeBlockView(CodeText(language: "diff", text: raw)) }
        }
    }
}

private struct ChatLongText: View {
    let text: String

    var body: some View {
        let shown = ChatShownText(text)
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            MarkdownView(MarkdownDocument(shown.text))
            if shown.isCut {
                SkynetText(
                    Localized.text("mobile.chat.detail.cut"), style: TypeTokens.caption, color: ColorTokens.text2)
            }
        }
    }
}
