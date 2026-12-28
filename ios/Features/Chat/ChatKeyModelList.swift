import SkynetCore
import SkynetUI
import SwiftUI

/// The group "Your keys" of the model list. Without a saved key it shows nothing.
struct ChatKeyModelList: View {
    let page: ChatPageStore
    let keys: ProviderKeysModel
    let onDone: () -> Void
    /// The key that the person tested here. A notice of the Account page does not belong in this list.
    @State private var tested: String?

    private var saved: [ProviderKey] { keys.state.keys ?? [] }
    private var picked: String? { page.input.state.model?.id }

    private var groups: [ProviderKeyGroup] {
        if case .ready(let models) = page.setup.state.keyModels {
            return ProviderKeyGroup.groups(keys: saved, models: models)
        }
        return ProviderKeyGroup.groups(keys: saved, models: [])
    }

    var body: some View {
        // A task needs a view that is always there, also without a key.
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            if let failure = keys.state.loadFailure {
                SkynetBanner(
                    Localized.text(failure.textKey), kind: .warning,
                    actionTitle: Localized.text("mobile.common.retry")
                ) { Task { await keys.flow.load() } }
            }
            if !groups.isEmpty {
                ChatListHeader(title: Localized.text("mobile.composer.model.your_keys"))
                let working = groups.filter { $0.key.state == .works }
                if !working.isEmpty {
                    ChatLoadView(load: page.setup.state.keyModels) {
                        await page.setup.model.loadKeyModels()
                    } content: { _ in
                        ForEach(working) { models($0) }
                    }
                }
                ForEach(groups.filter { $0.key.state != .works }) { untested($0.key) }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await keys.flow.load() }
        .onDisappear { if tested != nil { keys.flow.closeNotice() } }
        // An add, a test or a deletion changes the keys, and then the server has other models.
        .task(id: saved) {
            if saved.contains(where: { $0.state == .works }) { await page.setup.model.loadKeyModels() }
        }
    }

    @ViewBuilder private func models(_ group: ProviderKeyGroup) -> some View {
        ForEach(group.models) { model in
            ChatPickRow(title: model.name, detail: payer(group.key), isPicked: picked == model.id) {
                page.composer.setModel(model)
                onDone()
            }
        }
        if group.models.isEmpty {
            SkynetListRow(
                payer(group.key), detail: Localized.text("mobile.composer.model.key_no_models"), icon: .key)
        }
    }

    /// A key that did not pass its test.
    @ViewBuilder private func untested(_ key: ProviderKey) -> some View {
        SkynetListRow(payer(key), value: Localized.text(key.state.textKey), icon: .key)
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

    private func payer(_ key: ProviderKey) -> String { Localized.text("mobile.composer.model.your_key", key.name) }
}

/// The name of a group in a list of the settings.
struct ChatListHeader: View {
    let title: String

    var body: some View {
        SkynetText(title, style: TypeTokens.heading)
            .accessibilityAddTraits(.isHeader)
            .padding(.top, SpacingTokens.sm)
    }
}
