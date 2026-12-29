#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

enum ComputerNewChatPicker: String, Identifiable {
    case place, folder, branch, model, account, effort, mode

    var id: Self { self }
    var titleKey: String { "mobile.computer_new_chat.\(rawValue)" }
}

/// The list behind one chip. A choice that is not possible now is gray and says why.
struct ComputerNewChatPickerView: View {
    let model: ComputerNewChatModel
    let picker: ComputerNewChatPicker
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                switch picker {
                case .place: places
                case .folder: folders
                case .branch: branches
                case .model: models
                case .account: accounts
                case .effort: efforts
                case .mode: modes
                }
            }
            .navigationTitle(LocalizedStringKey(picker.titleKey))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("mobile.computers.close") { dismiss() }
                }
            }
        }
    }

    @ViewBuilder private var places: some View {
        option(Localized.text("mobile.computer_new_chat.cloud"), isSelected: model.place == .cloud) {
            Task { await model.select(.cloud) }
        }
        Section {
            ForEach(model.rows) { row in
                Button {
                    dismiss()
                    Task { await model.select(.computer(row.id)) }
                } label: {
                    ComputerRowView(row: row)
                }
                .disabled(!model.canSelect(.computer(row.id)))
                .accessibilityAddTraits(model.place == .computer(row.id) ? .isSelected : [])
            }
            if let failure = model.computers.loadFailure { Text(Localized.text(failure.textKey)) }
            Button("mobile.computer_new_chat.check_again") { Task { await model.computers.load() } }
        } header: {
            Text("mobile.computers.title")
        }
    }

    @ViewBuilder private var folders: some View {
        if model.report?.hasNoPlace == true { Text("mobile.computer_new_chat.no_folders") }
        if let folders = model.report?.folders, !folders.isEmpty {
            Section("mobile.computer_new_chat.folders") {
                ForEach(folders) { folder in
                    option(ComputerText.name(folder.name), isSelected: model.target == .folder(folder.id)) {
                        model.choose(folder: folder.id)
                    }
                }
            }
        }
        if let repositories = model.report?.repositories, !repositories.isEmpty {
            Section("mobile.computer_new_chat.repositories") {
                ForEach(repositories) { repository in
                    let place = ComputerNewChatTarget.repository(repository.id, branch: nil)
                    let isSelected = model.target?.memoryKey == place.memoryKey
                    option(ComputerText.name(repository.name), isSelected: isSelected) {
                        model.choose(repository: repository.id)
                    }
                }
            }
        }
    }

    @ViewBuilder private var branches: some View {
        if case .repository(let id, let chosen) = model.target,
            let repository = model.report?.repositories.first(where: { $0.id == id })
        {
            ForEach(repository.branches, id: \.self) { branch in
                option(ComputerText.name(branch), isSelected: branch == chosen) { model.choose(branch: branch) }
            }
        }
    }

    private var models: some View {
        ForEach(model.report?.groups ?? []) { group in
            Section {
                ForEach(group.models) { item in
                    let block = model.report?.block(of: item)
                    option(
                        ComputerText.name(item.name), detail: detail(of: item, block, in: group),
                        isSelected: item.id == model.settings?.model, isDisabled: block != nil
                    ) { model.choose(model: item.id) }
                }
            } header: {
                Text(verbatim: title(of: group))
            } footer: {
                if let block = group.block {
                    Text(verbatim: text(of: block))
                } else if group.isUnsure {
                    Text("mobile.computer_new_chat.sign_in_unknown")
                }
            }
        }
    }

    private func title(of group: ComputerNewChatGroup) -> String {
        switch group.id {
        case .cli: Localized.text("mobile.computer_new_chat.payer.cli", ComputerText.name(group.name ?? ""))
        case .credit: Localized.text("mobile.computer_new_chat.payer.credit")
        case .keys: Localized.text("mobile.computer_new_chat.payer.keys")
        }
    }

    /// The key that pays, and the reason when only this model is gray.
    private func detail(
        of item: ComputerNewChatReport.Model, _ block: ComputerNewChatBlock?, in group: ComputerNewChatGroup
    ) -> String? {
        var parts: [String] = []
        if let key = model.report?.key(of: item) {
            parts.append(ComputerText.name("\(key.label) ••••\(key.lastCharacters)"))
            if key.works == .unknown { parts.append(Localized.text("mobile.computer_new_chat.key_unknown")) }
        }
        if let block, group.block == nil { parts.append(text(of: block)) }
        return parts.isEmpty ? nil : parts.joined(separator: "\n")
    }

    private func text(of block: ComputerNewChatBlock) -> String {
        if case .paused(let pause) = block { return text(of: pause) }
        return Localized.text(block.textKey)
    }

    private func text(of pause: ComputerNewChatReport.Pause) -> String {
        guard case .limitReached(let end?) = pause else { return Localized.text(pause.textKey) }
        let style = Date.FormatStyle(date: .abbreviated, time: .shortened, locale: Localized.locale)
        return Localized.text(pause.textKey, end.formatted(style))
    }

    private var accounts: some View {
        ForEach(model.accounts) { account in
            option(
                ComputerText.name(account.name), detail: account.pause.map(text),
                isSelected: account.id == model.settings?.accountID, isDisabled: account.pause != nil
            ) { model.choose(account: account.id) }
        }
    }

    @ViewBuilder private var efforts: some View {
        option(Self.effortName(nil), isSelected: model.settings?.effort == nil) { model.choose(effort: nil) }
        ForEach(model.model?.efforts ?? [], id: \.self) { level in
            option(Self.effortName(level), isSelected: level == model.settings?.effort) {
                model.choose(effort: level)
            }
        }
    }

    static func effortName(_ level: String?) -> String {
        guard let level else { return Localized.text("mobile.computer_new_chat.effort.default") }
        return ComputerNewChatEffort.textKey(level).map { Localized.text($0) } ?? ComputerText.name(level)
    }

    private var modes: some View {
        ForEach(model.modes, id: \.self) { mode in
            let isAboveLimit = model.isAboveLimit(mode)
            let reason = isAboveLimit ? "mobile.computer_new_chat.mode.above_limit" : nil
            option(
                Localized.text(mode.textKey),
                detail: [mode.effectKey, reason].compactMap { $0.map { Localized.text($0) } }.joined(separator: "\n"),
                isSelected: mode == model.settings?.mode, isDisabled: isAboveLimit
            ) { model.choose(mode: mode) }
        }
    }

    private func option(
        _ title: String, detail: String? = nil, isSelected: Bool, isDisabled: Bool = false,
        choose: @escaping () -> Void
    ) -> some View {
        Button {
            choose()
            dismiss()
        } label: {
            HStack {
                VStack(alignment: .leading) {
                    Text(verbatim: title)
                    if let detail, !detail.isEmpty {
                        Text(verbatim: detail).font(.footnote).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                if isSelected { Image(systemName: "checkmark").accessibilityHidden(true) }
            }
        }
        .disabled(isDisabled)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}
#endif
