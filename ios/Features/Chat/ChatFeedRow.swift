import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// One row of the transcript. It knows nothing about the list around it.
struct ChatFeedRow: View {
    let item: ChatItem
    /// Whether the row belongs to the newest turn. Only that turn can run again.
    let isNewest: Bool
    let store: ChatStore

    var body: some View {
        content.frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var content: some View {
        switch item {
        case .row(let row, let isOpen):
            switch row.content {
            case .compaction:
                SkynetListRow(Localized.text("mobile.chat.compaction"), icon: .chatText) {
                    store.openDetail(item, title: Localized.text("mobile.chat.compaction"))
                }
            case .modelChange(let change):
                SkynetText(
                    Localized.text("mobile.chat.model_changed", shownModel(change.from), shownModel(change.to)),
                    style: TypeTokens.secondary, color: ColorTokens.text2)
            case .startSteps(let steps): ChatStartRow(steps: steps)
            case .work(let work): ChatWorkRow(work: work, isOpen: isOpen) { store.toggle(row.id) }
            case .todos(let todos): ChatTodosRow(todos: todos)
            case .notice(let notice): ChatNoticeRow(notice: notice)
            // They come as `.text` and `.markdown`.
            case .user, .plan, .answer: EmptyView()
            case .working(let since): ChatWorkingRow(since: since)
            case .ending(let ending): ChatEndingRow(ending: ending, onRetry: retry(ending))
            }
        case .step(_, let step, let depth):
            ChatStepRow(step: step) { store.openDetail(item, title: $0) }
                .padding(.leading, indent(depth))
        case .text(_, let part, let depth):
            switch part.kind {
            case .user(let files): ChatUserRow(part: part, files: files)
            case .narration:
                SkynetText(part.text, style: TypeTokens.secondary, color: ColorTokens.text2)
                    .padding(.leading, indent(depth))
            }
        case .markdown(_, let part):
            switch part.text {
            case .answer: ChatAnswerBlock(part: part, store: store)
            case .plan: ChatPlanRow(block: part.block, isFirst: part.isFirst)
            }
        }
    }

    /// A model id without its provider.
    private func shownModel(_ id: String) -> String { id.split(separator: "/").last.map(String.init) ?? id }

    private func indent(_ depth: Int) -> CGFloat { SpacingTokens.lg * CGFloat(depth + 1) }

    private func retry(_ ending: ChatEnding) -> (() -> Void)? {
        guard isNewest, !store.isMirror else { return nil }
        switch ending.retry {
        case .load: return { Task { await store.model.refresh() } }
        case .send: return store.onSendAgain
        case nil: return nil
        }
    }
}

/// One block of an answer. A long press offers the report when the server stored the answer.
private struct ChatAnswerBlock: View {
    let part: ChatMarkdownBlock<MarkdownBlock>
    let store: ChatStore

    var body: some View {
        // SwiftUI shows no menu that has no item.
        MarkdownBlockView(part.block).contextMenu {
            if store.isMirror {
                if let open = store.onOpenFile {
                    ForEach(ComputerFileReference.names(in: part.block, below: store.answerFolder), id: \.self) { name in
                        Button { open(name) } label: {
                            Label { Text(verbatim: ComputerText.path(name)) } icon: { Image(systemName: "doc.text") }
                        }
                    }
                }
                if let id = part.messageID {
                    Button { store.mailReport = String(id) } label: {
                        Label("mobile.computer_chat.report", systemImage: "flag")
                    }
                }
            } else {
                ContentReportMenuItem(messageID: part.messageID, target: Bindable(store).reportTarget)
            }
        }
    }
}

private struct ChatUserRow: View {
    let part: ChatTextPart
    let files: [ChatToolMedia]

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if !part.text.isEmpty { SkynetText(part.text) }
            ForEach(Array(files.enumerated()), id: \.offset) { _, file in
                HStack(spacing: SpacingTokens.sm) {
                    SkynetIcon(.paperclip, size: 16)
                    SkynetText(
                        chatLeftToRight(file.shownName), style: TypeTokens.secondary, color: ColorTokens.text2)
                }
            }
        }
        .padding(SpacingTokens.md)
        .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.xl))
        .accessibilityElement(children: .combine)
        .accessibilityLabel(part.spoken(author: Localized.text("mobile.chat.you")))
        .padding(.leading, SpacingTokens.xxl)
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

/// The work of one answer, folded. A tap opens its steps.
private struct ChatWorkRow: View {
    let work: ChatWork
    let isOpen: Bool
    let onToggle: () -> Void

    var body: some View {
        Button(action: onToggle) {
            HStack(spacing: SpacingTokens.sm) {
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(title, style: TypeTokens.secondary, color: ColorTokens.text2)
                    if let current { SkynetText(current, style: TypeTokens.caption, color: ColorTokens.text3) }
                }
                SkynetIcon(isOpen ? .caretDown : .caretRight, size: 16).foregroundStyle(ColorTokens.text3.color)
            }
            .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityHint(Localized.text(isOpen ? "mobile.chat.work.hide" : "mobile.chat.work.show"))
    }

    private var title: String {
        if !work.isRunning, let seconds = work.seconds {
            return Localized.text("mobile.chat.work.ended", chatDuration(seconds, locale: Localized.locale))
        }
        return Localized.text("mobile.chat.work.steps", work.items.count)
    }

    private var current: String? { work.current.map { ChatStepText($0).title }.flatMap { $0.isEmpty ? nil : $0 } }
}

private struct ChatStepRow: View {
    let step: ChatWork.Item
    let onOpen: (_ title: String) -> Void

    var body: some View {
        switch step {
        // It comes as `.text`.
        case .narration: EmptyView()
        case .unknown(let name):
            VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                SkynetText(
                    Localized.text("mobile.chat.unknown"), style: TypeTokens.secondary, color: ColorTokens.text2)
                SkynetText(chatLeftToRight(name), style: TypeTokens.caption, color: ColorTokens.text3)
            }
            .accessibilityElement(children: .combine)
        case .thinking, .tool:
            let text = ChatStepText(step)
            SkynetListRow(text.title, detail: text.detail, value: text.state, icon: text.icon) { onOpen(text.title) }
        }
    }
}

/// The words and the icon of one step.
struct ChatStepText {
    let title: String
    let detail: String?
    /// Nil for a call that went well, because that needs no word.
    let state: String?
    let icon: Ph

    init(_ step: ChatWork.Item) {
        switch step {
        case .thinking(_, let part):
            (title, detail, state, icon) = (Localized.text("mobile.chat.thinking"), part.headline, nil, .brain)
        case .narration(_, let part):
            (title, detail, state, icon) = (part.headline ?? "", nil, nil, .chatText)
        case .unknown:
            (title, detail, state, icon) = (Localized.text("mobile.chat.unknown"), nil, nil, .question)
        case .tool(let tool):
            title = tool.kind.map { Localized.text($0.textKey) } ?? chatLeftToRight(tool.plainName)
            detail = tool.target.map(chatLeftToRight)
            state = tool.state == .done ? nil : Localized.text(tool.state.textKey)
            icon = Self.icon(tool.kind)
        }
    }

    private static func icon(_ kind: ChatToolKind?) -> Ph {
        switch kind {
        case .read: .fileText
        case .list: .folderOpen
        case .search: .magnifyingGlass
        case .web: .globe
        case .edit: .pencilSimple
        case .run: .terminalWindow
        case .code: .code
        case .image: .image
        case .agent: .robot
        case nil: .wrench
        }
    }
}

/// One block of a plan. The title and the line beside the blocks keep the plan apart from the answer.
private struct ChatPlanRow: View {
    let block: MarkdownBlock
    let isFirst: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if isFirst {
                SkynetText(Localized.text("mobile.chat.plan"), style: TypeTokens.heading)
                    .accessibilityAddTraits(.isHeader)
            }
            MarkdownBlockView(block)
        }
        .padding(.leading, SpacingTokens.md)
        .overlay(alignment: .leading) {
            Rectangle().fill(ColorTokens.border.color).frame(width: 3).accessibilityHidden(true)
        }
    }
}

private struct ChatTodosRow: View {
    let todos: ChatMessage.Todos

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetText(Localized.text("mobile.chat.todos.title"), style: TypeTokens.heading)
                .accessibilityAddTraits(.isHeader)
            if !todos.explanation.isEmpty {
                SkynetText(todos.explanation, style: TypeTokens.secondary, color: ColorTokens.text2)
            }
            ForEach(Array(todos.steps.enumerated()), id: \.offset) { _, step in
                HStack(alignment: .top, spacing: SpacingTokens.sm) {
                    SkynetIcon(icon(step.status), label: Localized.text(step.status.textKey))
                        .foregroundStyle((step.status == .completed ? ColorTokens.success : ColorTokens.text3).color)
                    SkynetText(
                        step.status == .inProgress ? step.activeForm ?? step.step : step.step,
                        style: TypeTokens.secondary)
                }
                .accessibilityElement(children: .combine)
            }
            if todos.cutShort {
                SkynetText(
                    Localized.text("mobile.chat.todos.cut"), style: TypeTokens.caption, color: ColorTokens.text2)
            }
        }
        .chatCard()
    }

    private func icon(_ status: ChatTodoStep.Status) -> Ph {
        switch status {
        case .pending: .circle
        case .inProgress: .circleDashed
        case .completed: .checkCircle
        }
    }
}

private struct ChatStartRow: View {
    let steps: [ChatStartStep]

    var body: some View {
        if let start = ChatStart(steps) {
            if start.hasFailed {
                SkynetBanner(Localized.text(start.textKey), kind: .error)
            } else {
                ChatBusyLine(text: Localized.text(start.textKey))
            }
        }
    }
}

private struct ChatNoticeRow: View {
    let notice: ChatNotice

    var body: some View {
        SkynetBanner(notice.message.isEmpty ? Localized.text(notice.textKey ?? "") : notice.message, kind: kind)
    }

    private var kind: BannerKind {
        switch notice.level {
        case "warning": .warning
        case "error": .error
        default: .info
        }
    }
}

/// The turn runs. The time counts up.
private struct ChatWorkingRow: View {
    let since: Date

    var body: some View {
        TimelineView(.periodic(from: since, by: 1)) { context in
            ChatBusyLine(
                text: Localized.text(
                    "mobile.chat.work.running",
                    chatDuration(context.date.timeIntervalSince(since), locale: Localized.locale)))
        }
        .accessibilityAddTraits(.updatesFrequently)
    }
}

private struct ChatBusyLine: View {
    let text: String

    var body: some View {
        HStack(spacing: SpacingTokens.sm) {
            ProgressView().accessibilityHidden(true)
            SkynetText(text, style: TypeTokens.secondary, color: ColorTokens.text2)
        }
        .accessibilityElement(children: .combine)
    }
}

private struct ChatEndingRow: View {
    let ending: ChatEnding
    let onRetry: (() -> Void)?

    var body: some View {
        let text = Localized.text(ending.textKey)
        let kind: BannerKind = ending.isError ? .error : .warning
        if let onRetry {
            SkynetBanner(text, kind: kind, actionTitle: Localized.text("mobile.common.retry"), action: onRetry)
        } else if ending == .cut || ending == .unanswered {
            SkynetText(text, style: TypeTokens.caption, color: ColorTokens.text2)
        } else {
            SkynetBanner(text, kind: kind)
        }
    }
}

extension View {
    func chatCard() -> some View {
        frame(maxWidth: .infinity, alignment: .leading)
            .padding(SpacingTokens.md)
            .overlay(RoundedRectangle(cornerRadius: RadiusTokens.xl).stroke(ColorTokens.border.color))
    }
}
