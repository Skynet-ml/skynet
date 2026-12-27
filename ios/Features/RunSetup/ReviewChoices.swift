import SkynetCore
import SkynetUI
import SwiftUI

// The content of the sheets that the review opens.

struct EngineChoices: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        OptionsLoader(state: state, model: model) { options in
            ForEach(options.engines) { engine in
                SetupChoice(
                    title: engine.name,
                    detail: engine.isAvailable ? nil : Localized.setup("review.unavailable"),
                    isChosen: engine.id == state.review?.engine
                ) {
                    dismiss()
                    Task { await model.setEngine(engine) }
                }
                .disabled(!engine.isAvailable)
            }
        }
    }
}

struct ModelChoices: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        OptionsLoader(state: state, model: model) { options in
            LazyVStack(alignment: .leading, spacing: SpacingTokens.lg) {
                group(Localized.setup("payment.credit"), options.creditModels)
                group(Localized.setup("payment.keys"), options.keyModels)
            }
        }
    }

    @ViewBuilder private func group(_ title: String, _ choices: [RunSetupModelChoice]) -> some View {
        if !choices.isEmpty {
            SetupSection(title: title) {
                ForEach(choices, id: \.self) { choice in
                    SetupChoice(title: choice.label, detail: choice.keyProvider, isChosen: isChosen(choice)) {
                        dismiss()
                        Task { await model.setModel(choice) }
                    }
                }
            }
        }
    }

    private func isChosen(_ choice: RunSetupModelChoice) -> Bool {
        guard let main = state.review?.models.first(where: \.isMain) else { return false }
        return main.name == choice.name && state.payments[main.role] == choice.payment
    }
}

struct PaymentChoices: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    let role: String
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let item = state.review?.models.first { $0.role == role }
        if let item { SkynetText(Localized.leftToRight(item.name), color: ColorTokens.text2) }
        ForEach(item?.choices ?? [], id: \.payment) { choice in
            SetupChoice(
                title: choice.name, detail: choice.works ? nil : Localized.setup("payment.key_fails"),
                isChosen: state.payments[role] == choice.payment
            ) {
                dismiss()
                model.setPayment(choice.payment, role: role)
            }
            .disabled(!choice.works)
        }
    }
}

struct LimitEditor: View {
    let onSave: (Int) -> Void
    @State private var text: String
    @Environment(\.dismiss) private var dismiss

    init(cents: Int?, onSave: @escaping (Int) -> Void) {
        self.onSave = onSave
        _text = State(initialValue: cents.map(RunSetupLimit.text) ?? "")
    }

    var body: some View {
        let cents = RunSetupLimit.cents(from: text)
        SetupField(label: Localized.setup("review.limit"), text: $text, keyboard: .decimalPad)
        // The amount as it will show, so that a wrong separator is easy to see.
        SkynetText(
            cents.map(Localized.money) ?? Localized.setup("limit.invalid", "5.00"),
            style: TypeTokens.secondary, color: ColorTokens.text2)
        SkynetButton(Localized.text("mobile.common.done")) {
            guard let cents else { return }
            dismiss()
            onSave(cents)
        }
        .disabled(cents == nil)
    }
}

/// Shows the options, or why they are not there.
private struct OptionsLoader<Content: View>: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    @ViewBuilder let content: (RunSetupOptions) -> Content

    var body: some View {
        if let options = state.options {
            content(options)
        } else if let problem = state.optionsProblem {
            SkynetBanner(
                Localized.setup(problem.text), kind: .error, actionTitle: Localized.text("mobile.common.retry")
            ) { Task { await model.loadOptions() } }
        } else {
            SetupLoading()
        }
    }
}
