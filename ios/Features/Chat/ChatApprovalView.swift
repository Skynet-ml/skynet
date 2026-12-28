import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// What the agent wants to do, in full, and the answers of the person.
struct ChatApprovalView: View {
    let card: ChatApprovalCard
    let composer: ChatComposer
    @State private var noteChoice: ChatApprovalChoice?
    @State private var note = ""
    /// False for a moment after the buttons changed, so that a double tap never answers the next question.
    @State private var isReady = false
    @ScaledMetric(relativeTo: .body) private var longestBox: CGFloat = 220

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            HStack(alignment: .top) {
                SkynetText(title, style: TypeTokens.heading)
                    .accessibilityAddTraits(.isHeader)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if case .closed = card.phase {
                    SkynetButton(icon: .x, label: Localized.text("mobile.common.close")) {
                        composer.dismissApproval(card.id)
                    }
                }
            }
            ForEach(card.warningKeys, id: \.self) { SkynetText(Localized.text($0), style: TypeTokens.secondary) }
            let lines = lines
            if !lines.isEmpty {
                ChatFittedScroll(longest: longestBox) {
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(lines.enumerated()), id: \.offset) { _, line in line }
                    }
                    .padding(SpacingTokens.md)
                }
                .background(ColorTokens.muted.color, in: RoundedRectangle(cornerRadius: RadiusTokens.lg))
            }
            if let key = card.phaseTextKey { SkynetText(Localized.text(key), style: TypeTokens.secondary) }
            answers
        }
        .chatCard()
        .onAppear { if !card.isOld { AccessibilityNotification.Announcement(title).post() } }
        .task(id: Step(phase: card.phase, note: noteChoice)) {
            isReady = false
            try? await Task.sleep(for: .milliseconds(600))
            if !Task.isCancelled { isReady = true }
        }
    }

    private struct Step: Equatable {
        let phase: ChatApprovalCard.Phase
        let note: ChatApprovalChoice?
    }

    private var title: String {
        card.approval.title ?? card.titleKey.map { Localized.text($0) } ?? chatLeftToRight(card.approval.tool)
    }

    /// The whole request. The lazy list draws only the parts on the screen.
    private var lines: [ChatApprovalLine] {
        var lines: [ChatApprovalLine] = []
        func add(_ label: String?, _ text: String) {
            if let label { lines.append(ChatApprovalLine(text: label, isLabel: true)) }
            lines += chatTextParts(text).map { ChatApprovalLine(text: $0, isLabel: false) }
        }
        if let text = card.text { add(nil, text) }
        for field in card.fields { add(chatLeftToRight(field.path.joined(separator: ".")), field.text) }
        for part in card.pullParts { add(Localized.text(part.textKey), part.text) }
        return lines
    }

    @ViewBuilder private var answers: some View {
        switch card.phase {
        case .open, .failed:
            if let noteChoice { noteField(noteChoice) } else { choices }
        case .confirming:
            SkynetButton(Localized.text("mobile.common.cancel"), kind: .secondary) {
                composer.cancelConfirmation(card.id)
            }
            SkynetButton(Localized.text("mobile.composer.approval.confirm")) {
                Task { await composer.confirmApproval(card.id) }
            }
            .disabled(!isReady)
        case .sending:
            ProgressView().accessibilityLabel(Localized.text("mobile.common.loading"))
        case .sent, .closed:
            EmptyView()
        }
    }

    private var choices: some View {
        ForEach(Array(card.choices.enumerated()), id: \.offset) { index, choice in
            SkynetButton(Localized.text(choice.wordsKey), kind: index == 0 ? .primary : .secondary) {
                if choice.takesNote {
                    noteChoice = choice
                } else {
                    Task { await composer.choose(choice, approval: card.id) }
                }
            }
            .disabled(!isReady)
        }
    }

    @ViewBuilder private func noteField(_ choice: ChatApprovalChoice) -> some View {
        let label = Localized.text(
            choice == .decline ? "mobile.composer.approval.decline_note" : "mobile.composer.approval.once_note")
        SkynetText(label, style: TypeTokens.secondary)
        ChatField(label: label, text: $note)
        HStack(spacing: SpacingTokens.sm) {
            SkynetButton(Localized.text("mobile.common.cancel"), kind: .secondary) { noteChoice = nil }
            SkynetButton(Localized.text("mobile.composer.send")) {
                Task { await composer.choose(choice, approval: card.id, note: note) }
            }
            .disabled(!isReady)
        }
    }
}

/// One part of the request. It wraps, so that nothing of a long line is out of sight.
private struct ChatApprovalLine: View {
    let text: String
    let isLabel: Bool

    var body: some View {
        if isLabel {
            SkynetText(text, style: TypeTokens.caption, color: ColorTokens.text2)
                .padding(.top, SpacingTokens.xs)
                .accessibilityAddTraits(.isHeader)
        } else {
            SkynetText(text, style: TypeTokens.code, color: ColorTokens.codeText)
                .frame(maxWidth: .infinity, alignment: .leading)
                .environment(\.layoutDirection, .leftToRight)
        }
    }
}

/// The questions of the agent. The answers go as the next message, together with the draft.
struct ChatQuestionView: View {
    let card: ChatQuestionCard
    let page: ChatPageStore

    private var composer: ChatComposer { page.composer }

    var body: some View {
        let isSending = page.input.state.isSending
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            if !card.asked.title.isEmpty {
                SkynetText(card.asked.title, style: TypeTokens.heading).accessibilityAddTraits(.isHeader)
            }
            ForEach(Array(card.asked.questions.enumerated()), id: \.offset) { index, question in
                self.question(question, index)
            }
            HStack(spacing: SpacingTokens.sm) {
                SkynetButton(Localized.text("mobile.composer.question.skip"), kind: .secondary) {
                    Task { await composer.declineQuestion() }
                }
                .disabled(isSending)
                SkynetButton(Localized.text("mobile.composer.question.submit")) {
                    guard composer.action == .send else { return }
                    page.chat.showEnd()
                    Task { await composer.tap() }
                }
                .disabled(!card.hasAnswer || page.read(\.action) != .send)
            }
        }
        .chatCard()
        .disabled(isSending)
    }

    private func question(_ question: ChatAskedQuestions.Question, _ index: Int) -> some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if !question.header.isEmpty {
                SkynetText(question.header, style: TypeTokens.caption, color: ColorTokens.text2)
            }
            SkynetText(question.question)
            if question.multiSelect {
                SkynetText(
                    Localized.text("mobile.composer.question.many"), style: TypeTokens.caption,
                    color: ColorTokens.text2)
            }
            ForEach(Array(question.options.enumerated()), id: \.offset) { _, option in
                ChatPickRow(
                    title: option.label, detail: option.description,
                    isPicked: card.answers[index].picks.contains(option.label)
                ) {
                    composer.pick(option.label, question: index)
                }
            }
            ChatField(
                label: Localized.text("mobile.composer.question.other"),
                text: Binding(
                    get: { card.answers[index].other }, set: { composer.answer($0, question: index) }))
        }
    }
}

/// One thing of a list to pick.
struct ChatPickRow: View {
    let title: String
    var detail: String?
    let isPicked: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: SpacingTokens.md) {
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(title)
                    if let detail, !detail.isEmpty {
                        SkynetText(detail, style: TypeTokens.secondary, color: ColorTokens.text2)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                SkynetIcon(isPicked ? .checkCircle : .circle, weight: isPicked ? .fill : .regular)
                    .foregroundStyle((isPicked ? ColorTokens.primary : ColorTokens.text3).color)
            }
            .padding(.vertical, SpacingTokens.sm)
            .frame(minHeight: TouchTarget.minimum)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(isPicked ? .isSelected : [])
    }
}

/// A text field in the look of the draft.
struct ChatField: View {
    let label: String
    @Binding var text: String

    var body: some View {
        TextField(text: $text, prompt: Text(verbatim: label), axis: .vertical) { Text(verbatim: label) }
            .skynetFont(TypeTokens.body)
            .foregroundStyle(ColorTokens.text1.color)
            .lineLimit(1...6)
            .padding(.horizontal, SpacingTokens.md)
            .padding(.vertical, SpacingTokens.sm)
            .frame(minHeight: TouchTarget.minimum)
            .overlay(RoundedRectangle(cornerRadius: RadiusTokens.xl).stroke(ColorTokens.border.color))
    }
}
