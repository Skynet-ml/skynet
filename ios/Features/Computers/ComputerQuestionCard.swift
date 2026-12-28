#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SwiftUI

struct ComputerQuestionCard<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>
    let question: ComputerChatQuestion

    private var answers: ComputerQuestionAnswers { model.answers(to: question) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(question.items) { item in
                Text(verbatim: ComputerText.name(item.text)).font(.headline)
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
            Button("mobile.computer_chat.question.send") {
                guard let complete = answers.complete(for: question) else { return }
                Task { await model.answer(question, complete) }
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.large)
            .disabled(
                model.obstacle != nil || model.isWorking || model.answeredHere.contains(question.id)
                    || answers.complete(for: question) == nil)
        }
        .computerCard()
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

private struct ComputerOptionRow: View {
    let option: ComputerChatQuestion.Option
    let isPicked: Bool

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Image(systemName: isPicked ? "checkmark.circle.fill" : "circle").accessibilityHidden(true)
            VStack(alignment: .leading) {
                Text(verbatim: ComputerText.name(option.label))
                if !option.details.isEmpty {
                    Text(verbatim: ComputerText.name(option.details)).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
        .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
        .contentShape(.rect)
    }
}
#endif
