import SkynetCore
import SkynetUI
import SwiftUI

/// Step 4: the setup as the server reads it. The person can change the engine, the model, the payment
/// and the budget limit here. The chat changes the rest.
struct ReviewStepView: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    let onAskForChange: () -> Void
    let onContinue: () -> Void

    @State private var showsEngines = false
    @State private var showsModels = false
    @State private var showsLimit = false
    /// The role of the model whose payment the person changes.
    @State private var paymentRole: String?
    @State private var showsPayments = false

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xl) {
            ReviewBanners(state: state, model: model)
            switch state.phase {
            case .loading:
                SetupLoading()
            case .failed(let problem):
                SkynetBanner(
                    Localized.setup(problem.text), kind: .error, actionTitle: Localized.text("mobile.common.retry")
                ) { Task { await model.refresh() } }
            case .noSetup:
                SkynetEmptyState(
                    icon: .chatCircle, title: Localized.setup("no_setup.title"),
                    message: Localized.setup("no_setup.body"), actionTitle: Localized.setup("review.ask_change"),
                    action: onAskForChange)
            case .ready:
                if let review = state.review { content(review) }
            }
        }
        .task { await model.loadOptions() }
        .skynetSheet(Localized.setup("review.engine"), isPresented: $showsEngines) {
            EngineChoices(state: state, model: model)
        }
        .skynetSheet(Localized.setup("review.model"), isPresented: $showsModels) {
            ModelChoices(state: state, model: model)
        }
        .skynetSheet(Localized.setup("review.limit"), isPresented: $showsLimit) {
            LimitEditor(cents: state.limitCents) { model.setLimit(cents: $0) }
        }
        .skynetSheet(Localized.setup("review.payment"), isPresented: $showsPayments) {
            if let role = paymentRole { PaymentChoices(state: state, model: model, role: role) }
        }
    }

    @ViewBuilder private func content(_ review: RunSetupReview) -> some View {
        blockers
        SetupSection(title: Localized.setup("goal.title")) {
            SkynetText(review.goal ?? Localized.setup("review.none"))
        }
        SetupSection(title: Localized.setup("repository.title")) {
            SkynetListRow(
                review.repository.map(leftToRight) ?? Localized.setup("review.none"),
                detail: review.branch.map(leftToRight), icon: .gitBranch)
            if !review.editablePaths.isEmpty {
                SkynetText(Localized.setup("review.paths"), style: TypeTokens.secondary, color: ColorTokens.text3)
                SkynetCode(review.editablePaths.joined(separator: "\n"))
            }
        }
        SetupSection(title: Localized.setup("review.metric")) {
            if let metric = review.metric {
                SkynetCode(metric)
            } else {
                SkynetText(Localized.setup("review.none"), color: ColorTokens.text2)
            }
        }
        if review.inputs.rowCount != nil || review.inputs.label != nil {
            SetupSection(title: Localized.setup("review.inputs")) {
                SkynetListRow(
                    review.inputs.label ?? review.inputs.fields.joined(separator: ", "),
                    value: review.inputs.rowCount.map { Localized.text("mobile.run_setup.review.rows", $0) })
            }
        }
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            SkynetListRow(
                Localized.setup("review.engine"), detail: engineName(review.engine), icon: .cpu,
                action: changeAction { showsEngines = true })
            ForEach(review.models, id: \.role) { item in
                SkynetListRow(
                    Localized.setup("review.model"), detail: leftToRight(item.name), icon: .cube,
                    // Only the main model has a choice on the phone.
                    action: item.isMain ? changeAction { showsModels = true } : nil)
                SkynetListRow(
                    Localized.setup("review.payment"), detail: paymentName(item), icon: .wallet,
                    action: changeAction {
                        paymentRole = item.role
                        showsPayments = true
                    })
            }
            SkynetListRow(
                Localized.setup("review.limit"),
                detail: state.limitCents.map(Localized.money) ?? Localized.setup("review.none"), icon: .gauge,
                action: changeAction { showsLimit = true })
        }
        if state.busy == .change { SetupLoading() }
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetButton(Localized.setup("continue"), action: onContinue)
                .accessibilityIdentifier("setup-continue")
                .disabled(!state.canStart)
            SkynetButton(Localized.setup("review.ask_change"), kind: .secondary, action: onAskForChange)
        }
    }

    @ViewBuilder private var blockers: some View {
        ForEach(state.fixable, id: \.self) { SkynetBanner(Localized.setup($0.text), kind: .warning) }
        if !state.missing.isEmpty {
            SetupSection(title: Localized.setup("missing.title")) { list(state.missing) }
        }
        if !state.onComputer.isEmpty {
            SetupSection(title: Localized.setup("computer.title")) {
                list(state.onComputer)
                SkynetText(Localized.setup("computer.saved"), style: TypeTokens.secondary, color: ColorTokens.text2)
            }
        }
    }

    private func list(_ blockers: [RunSetupBlocker]) -> some View {
        ForEach(blockers, id: \.self) { SkynetListRow(Localized.setup($0.text), icon: .circle) }
    }

    /// `nil` makes the row plain text, so a setup that is open on another device has no button.
    private func changeAction(_ action: @escaping () -> Void) -> (() -> Void)? {
        state.canChange ? action : nil
    }

    private func engineName(_ id: String?) -> String {
        guard let id else { return Localized.setup("review.none") }
        return state.options?.engines.first { $0.id == id }?.name ?? RunSetupEngine.name(id: id)
    }

    private func paymentName(_ item: RunSetupModel) -> String {
        guard let payment = state.payments[item.role] else { return Localized.setup("review.none") }
        return item.choices.first { $0.payment == payment }?.name ?? payment.name
    }
}

/// What the person must know before all else: no network, a lease of another client, or a problem.
struct ReviewBanners: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel

    var body: some View {
        if state.isOffline, state.phase == .ready || state.pendingStart != nil {
            SkynetBanner(Localized.text("errors.network"), kind: .warning)
        }
        if let lease = state.lease.text { SkynetBanner(Localized.setup(lease)) }
        // The banner of the lease already says it.
        if let notice = state.notice, notice.text != state.lease.text {
            if state.pendingStart == nil {
                SkynetBanner(Localized.setup(notice.text), kind: .warning) { model.dismissNotice() }
            } else {
                SkynetBanner(Localized.setup(notice.text), kind: .warning)
            }
        }
    }
}

extension RunSetupEngine {
    var name: String { label ?? Self.name(id: id) }

    static func name(id: String) -> String { id == autoID ? Localized.setup("review.engine_auto") : id }
}

extension RunSetupPayment {
    /// Without the person's own name for a key, the provider names it.
    var name: String {
        switch self {
        case .credit: Localized.setup("payment.credit")
        case .key(let provider): provider
        }
    }
}

extension RunSetupPaymentChoice {
    var name: String {
        let name = label ?? payment.name
        return last4.map { "\(name) \(leftToRight("…\($0)"))" } ?? name
    }
}
