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
                    SetupChoice(title: choice.label, detail: choice.payment.keyName, isChosen: isChosen(choice)) {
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

/// Skynet credit, and each of the person's keys.
struct PaymentChoices: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    let keys: ProviderKeysModel
    let role: String
    /// The key that the person tested here. A notice of the Account page does not belong in this list.
    @State private var tested: String?
    @State private var addsKey = false
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        if let item = state.review?.models.first(where: { $0.role == role }) {
            SkynetText(leftToRight(item.name), color: ColorTokens.text2)
            choice(.credit, canPay: item.choices.contains(.credit), detail: Localized.setup("review.unavailable"))
            if let failure = keys.state.loadFailure {
                SkynetBanner(
                    Localized.text(failure.textKey), kind: .warning,
                    actionTitle: Localized.text("mobile.common.retry")
                ) { Task { await keys.flow.load() } }
            }
            ForEach(RunSetupKeyChoice.all(keys: keys.state.keys ?? [], for: item)) { key in
                if key.key.state == .works {
                    choice(key.payment, canPay: key.canPay, detail: Localized.setup("payment.not_for_model"))
                } else {
                    untested(key)
                }
            }
        }
        SkynetButton(Localized.text("mobile.provider_keys.add"), icon: .key, kind: .secondary) { addsKey = true }
            .sheet(isPresented: $addsKey) { ProviderKeyAddView(model: keys) }
            .closesForNewScreen($addsKey)
            .onDisappear { if tested != nil { keys.flow.closeNotice() } }
    }

    private func choice(_ payment: RunSetupPayment, canPay: Bool, detail: String) -> some View {
        SetupChoice(
            title: payment.name, detail: canPay ? nil : detail, isChosen: state.payments[role] == payment
        ) {
            dismiss()
            model.setPayment(payment, role: role)
        }
        .disabled(!canPay || !state.canChange)
    }

    /// A key that did not pass its test cannot pay. The test can change this.
    @ViewBuilder private func untested(_ choice: RunSetupKeyChoice) -> some View {
        let key = choice.key
        SkynetListRow(choice.payment.name, value: Localized.text(key.state.textKey), icon: .key)
        if tested == key.id, case .failed(let failure) = keys.state.notice {
            StepFailure(textKey: failure.textKey)
        }
        SkynetButton(Localized.text("mobile.provider_keys.test"), kind: .secondary) {
            tested = key.id
            Task { await keys.flow.test(key.id) }
        }
        .disabled(keys.state.busy.contains(key.id))
        .accessibilityLabel("\(Localized.text("mobile.provider_keys.test")), \(key.name)")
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
