import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// What the person can set for a chat. The place of a chat is fixed after its first message.
private enum ChatSetting: Hashable {
    case repository, branch, environment, model, effort, trust

    var titleKey: String {
        switch self {
        case .repository: "mobile.composer.repository.label"
        case .branch: "mobile.composer.branch.label"
        case .environment: "mobile.composer.environment.label"
        case .model: "mobile.composer.model.label"
        case .effort: "mobile.composer.effort.label"
        case .trust: "mobile.composer.trust.label"
        }
    }

    var icon: Ph {
        switch self {
        case .repository: .githubLogo
        case .branch: .gitBranch
        case .environment: .cube
        case .model: .cpu
        case .effort: .gauge
        case .trust: .shieldCheck
        }
    }
}

/// The settings of the chat in one line that scrolls. A tap opens the list of one setting.
struct ChatSetupChips: View {
    let page: ChatPageStore
    @State private var isOpen = false
    @State private var opened = ChatSetting.model

    private var state: ChatComposer.State { page.input.state }

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: SpacingTokens.sm) {
                if page.read(\.isNewChat) {
                    HStack(spacing: SpacingTokens.xs) {
                        SkynetIcon(.cloud, size: 16)
                        SkynetText(Localized.text("mobile.chat.cloud"), style: TypeTokens.label)
                    }
                    .accessibilityElement(children: .combine)
                    chip(.repository, state.place.repository.map(chatLeftToRight) ?? text("repository.none"))
                    if state.place.repository != nil {
                        chip(.branch, state.place.branch.map(chatLeftToRight) ?? text("branch.default"))
                    }
                    chip(.environment, environment)
                }
                chip(.model, model)
                if state.model?.efforts.isEmpty == false {
                    chip(.effort, state.effort.map(effortText) ?? text("effort.default"))
                }
                chip(.trust, Localized.text(state.trustMode.nameKey))
            }
        }
        .scrollIndicators(.hidden)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(text("chips"))
        .skynetSheet(Localized.text(opened.titleKey), isPresented: $isOpen) {
            ChatSettingList(setting: opened, page: page) { isOpen = false }
        }
        .task {
            // The chip names the environment, so its list must be here before a tap.
            if state.place.environmentID != nil { await page.setup.model.loadEnvironments() }
        }
    }

    private var model: String {
        guard let model = state.model else { return text("model.auto") }
        guard let key = model.keyName else { return model.name }
        return "\(model.name) · \(Localized.text("mobile.composer.model.your_key", key))"
    }

    private var environment: String {
        guard let id = state.place.environmentID, case .ready(let all) = page.setup.state.environments,
            let name = all.first(where: { $0.id == id })?.name, !name.isEmpty
        else { return text("environment.default") }
        return name
    }

    private func chip(_ setting: ChatSetting, _ value: String) -> some View {
        SkynetButton(value, icon: setting.icon, kind: .secondary) {
            opened = setting
            isOpen = true
        }
        .accessibilityLabel("\(Localized.text(setting.titleKey)), \(value)")
    }

    private func text(_ key: String) -> String { Localized.text("mobile.composer.\(key)") }
}

private func effortText(_ level: String) -> String {
    ChatModelChoice.effortKey(level).map { Localized.text($0) } ?? level
}

/// The list of one setting. A pick closes its sheet.
private struct ChatSettingList: View {
    let setting: ChatSetting
    let page: ChatPageStore
    let onDone: () -> Void

    private var composer: ChatComposer { page.composer }
    private var state: ChatComposer.State { page.input.state }
    private var setup: ChatSetupStore { page.setup }

    var body: some View {
        LazyVStack(alignment: .leading, spacing: SpacingTokens.xs) {
            switch setting {
            case .repository: ChatRepositoryList(page: page, onDone: onDone)
            case .branch: branches
            case .environment: environments
            case .model: models
            case .effort: efforts
            case .trust: trustModes
            }
        }
        // On the whole list: a task on the rows of a lazy list runs again for each row that appears.
        .task(id: setting) { await load() }
    }

    private func load() async {
        switch setting {
        case .branch: await loadBranches()
        case .environment: await setup.model.loadEnvironments()
        case .model: await setup.model.loadModels()
        case .repository, .effort, .trust: break
        }
    }

    @ViewBuilder private var branches: some View {
        row(text("branch.default"), isPicked: state.place.branch == nil) { composer.setBranch(nil) }
        ChatLoadView(load: setup.state.branches) { await loadBranches() } content: { branches in
            ForEach(branches.names, id: \.self) { name in
                row(chatLeftToRight(name), isPicked: state.place.branch == name) { composer.setBranch(name) }
            }
        }
    }

    private func loadBranches() async {
        if let repository = state.place.repository { await setup.model.loadBranches(of: repository) }
    }

    @ViewBuilder private var environments: some View {
        ChatLoadView(load: setup.state.environments) { await setup.model.loadEnvironments() } content: { all in
            // The server makes the default environment only when a chat needs it.
            if !all.contains(where: \.isDefault) {
                row(text("environment.default"), isPicked: state.place.environmentID == nil) {
                    composer.setEnvironment(nil)
                }
            }
            ForEach(all) { environment in
                let picked = state.place.environmentID
                row(
                    environment.name.isEmpty ? text("environment.default") : environment.name,
                    isPicked: picked == environment.id || (picked == nil && environment.isDefault)
                ) {
                    composer.setEnvironment(environment.isDefault ? nil : environment.id)
                }
            }
        }
    }

    @ViewBuilder private var models: some View {
        if let keys = page.keys { ChatKeyModelList(page: page, keys: keys, onDone: onDone) }
        ChatListHeader(title: text("model.credit"))
        row(text("model.auto"), detail: text("model.credit"), isPicked: state.model == nil) { composer.setModel(nil) }
        ChatLoadView(load: setup.state.models) { await setup.model.loadModels() } content: { models in
            ForEach(models.filter(\.isFeatured) + models.filter { !$0.isFeatured }) { model in
                row(
                    model.name, detail: "\(model.provider)\n\(text("model.credit"))",
                    isPicked: state.model?.id == model.id
                ) {
                    composer.setModel(model)
                }
            }
        }
    }

    @ViewBuilder private var efforts: some View {
        row(
            text("effort.default"), detail: state.model?.defaultEffort.map(effortText), isPicked: state.effort == nil
        ) { composer.setEffort(nil) }
        ForEach(state.model?.efforts ?? [], id: \.self) { level in
            row(effortText(level), isPicked: state.effort == level) { composer.setEffort(level) }
        }
    }

    private var trustModes: some View {
        ForEach(ChatTrustMode.allCases, id: \.self) { mode in
            row(
                Localized.text(mode.nameKey), detail: Localized.text(mode.explanationKey),
                isPicked: state.trustMode == mode
            ) { composer.setTrustMode(mode) }
        }
    }

    private func row(
        _ title: String, detail: String? = nil, isPicked: Bool, pick: @escaping () -> Void
    ) -> some View {
        ChatPickRow(title: title, detail: detail, isPicked: isPicked) {
            pick()
            onDone()
        }
    }

    private func text(_ key: String) -> String { Localized.text("mobile.composer.\(key)") }
}

private struct ChatRepositoryList: View {
    let page: ChatPageStore
    let onDone: () -> Void
    @State private var search = ""

    private var picked: String? { page.input.state.place.repository }
    private var load: ChatSetupModel.Load<[ChatRepository]> { page.setup.state.repositories }

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xs) {
            row(Localized.text("mobile.composer.repository.none"), nil)
            switch load {
            case .notConnected:
                SkynetBanner(Localized.text("mobile.composer.github.not_connected"))
                GitHubConnectButton { await find() }
            case .expired:
                SkynetBanner(Localized.text("mobile.composer.github.expired"), kind: .warning)
                GitHubConnectButton { await find() }
            default: repositories
            }
        }
        // On a view that is always there, so that each opening of the list looks again, also after a banner.
        .task(id: search) { await find() }
    }

    @ViewBuilder private var repositories: some View {
        SkynetText(
            Localized.text("mobile.composer.repository.cost"), style: TypeTokens.caption, color: ColorTokens.text2)
        ChatField(label: Localized.text("mobile.composer.repository.search"), text: $search)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
        ChatLoadView(load: load) { await find() } content: { found in
            let typed = ChatRepository.typed(search).flatMap { name in
                found.contains { $0.id.lowercased() == name.lowercased() } ? nil : name
            }
            if let typed { row(chatLeftToRight(typed), typed) }
            ForEach(found) { row(chatLeftToRight($0.id), $0.id) }
            if found.isEmpty, typed == nil {
                SkynetText(Localized.text("mobile.composer.repository.empty"), color: ColorTokens.text2)
            }
        }
    }

    private func find() async { await page.setup.model.loadRepositories(search: search) }

    private func row(_ title: String, _ repository: String?) -> some View {
        ChatPickRow(title: title, isPicked: picked == repository) {
            page.composer.setRepository(repository)
            onDone()
        }
    }
}

/// What a list shows while it loads and when it did not load.
struct ChatLoadView<Value: Sendable & Equatable, Content: View>: View {
    let load: ChatSetupModel.Load<Value>
    let onRetry: () async -> Void
    @ViewBuilder let content: (Value) -> Content

    var body: some View {
        switch load {
        case .none, .loading:
            ProgressView()
                .accessibilityLabel(Localized.text("mobile.common.loading"))
                .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
        case .ready(let value):
            content(value)
        case .failed(let failure):
            retry(failure.textKey)
        case .notConnected:
            retry("mobile.composer.github.not_connected")
        case .expired:
            retry("mobile.composer.github.expired")
        }
    }

    private func retry(_ key: String) -> some View {
        SkynetBanner(
            Localized.text(key), kind: .warning, actionTitle: Localized.text("mobile.common.retry")
        ) { Task { await onRetry() } }
    }
}
