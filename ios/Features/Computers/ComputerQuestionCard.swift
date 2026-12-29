#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SwiftUI

struct ComputerQuestionCard<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>
    let question: ComputerChatQuestion

    private var answers: ComputerQuestionAnswers { model.answers(to: question) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let subagent = question.subagent {
                LabeledContent("mobile.computer_chat.approval.subagent") {
                    Text(verbatim: ComputerText.name(subagent))
                }
            }
            if question.canBeAnswered {
                ForEach(question.items) { item in
                    ComputerQuestionText(item: item)
                    if !item.isConfirmation { choices(item) }
                }
            } else {
                Text("mobile.computer_chat.question.on_computer").font(.headline)
            }
            buttons
        }
        .computerCard()
    }

    @ViewBuilder private func choices(_ item: ComputerChatQuestion.Item) -> some View {
        ForEach(item.options, id: \.label) { option in
            Button { change { $0.toggle(option.label, in: item) } } label: {
                ComputerOptionRow(option: option, isPicked: answers.isPicked(option.label, in: item))
            }
            .buttonStyle(.plain)
            .accessibilityAddTraits(answers.isPicked(option.label, in: item) ? .isSelected : [])
        }
        TextField("mobile.computer_chat.question.other", text: typed(item.id), axis: .vertical)
            .textFieldStyle(.roundedBorder)
    }

    private var buttons: some View {
        HStack {
            if question.isSkippable {
                Button(
                    question.isConfirmation
                        ? "mobile.computer_chat.question.decline" : "mobile.computer_chat.question.skip"
                ) {
                    Task { await model.skip(question) }
                }
                .buttonStyle(.bordered)
            }
            if question.canBeAnswered {
                if question.isConfirmation {
                    Button("mobile.computer_chat.question.accept") { Task { await model.accept(question) } }
                        .buttonStyle(.borderedProminent)
                } else {
                    Button("mobile.computer_chat.question.send") {
                        guard let complete = answers.complete(for: question) else { return }
                        Task { await model.answer(question, complete) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(answers.complete(for: question) == nil)
                }
            }
        }
        .controlSize(.large)
        .disabled(model.obstacle != nil || model.isWorking || model.answeredHere.contains(question.id))
    }

    private func typed(_ id: String) -> Binding<String> {
        Binding(get: { answers.typed[id] ?? "" }, set: { text in change { $0.typed[id] = text } })
    }

    private func change(_ edit: (inout ComputerQuestionAnswers) -> Void) {
        var new = answers
        edit(&new)
        model.setAnswers(new, to: question)
    }
}

/// All that the computer says about one question.
private struct ComputerQuestionText: View {
    let item: ComputerChatQuestion.Item

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if !item.header.isEmpty {
                Text(verbatim: ComputerText.name(item.header)).font(.subheadline).foregroundStyle(.secondary)
            }
            if !item.text.isEmpty { Text(verbatim: ComputerText.sentence(item.text)).font(.headline) }
            if !item.link.isEmpty {
                Text(verbatim: ComputerText.path(item.link))
                    .font(.footnote.monospaced())
                    .textSelection(.enabled)
                    .environment(\.layoutDirection, .leftToRight)
                if let page = item.page { Link("mobile.computer_chat.question.open_link", destination: page) }
            }
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct ComputerOptionRow: View {
    let option: ComputerChatQuestion.Option
    let isPicked: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Image(systemName: isPicked ? "checkmark.circle.fill" : "circle").accessibilityHidden(true)
            VStack(alignment: .leading) {
                Text(verbatim: ComputerText.name(option.label))
                if !option.details.isEmpty {
                    Text(verbatim: ComputerText.sentence(option.details)).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .contentShape(.rect)
    }
}
#endif
