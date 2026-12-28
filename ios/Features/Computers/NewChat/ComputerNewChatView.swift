#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

/// The "New chat" sheet. The place is first. Cloud shows the cloud composer of the Chat tab, which
/// gets the same draft. A computer shows its choices as chips above the composer.
struct ComputerNewChatView<Cloud: View>: View {
    @Bindable var model: ComputerNewChatModel
    let open: (ComputerNewChatModel.Started) -> Void
    let askConsent: () -> Void
    @ViewBuilder let cloud: (Binding<String>) -> Cloud
    @State private var picker: ComputerNewChatPicker?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 0) {
                ComputerNewChatChip(
                    title: "mobile.computer_new_chat.place", value: placeName, isDisabled: !model.canChange
                ) { picker = .place }
                .padding()
                if model.place == .cloud {
                    cloud($model.text)
                } else {
                    computer
                }
            }
            .navigationTitle("mobile.computer_new_chat.title")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("mobile.computers.close") { dismiss() }
                }
            }
        }
        .sheet(item: $picker) { ComputerNewChatPickerView(model: model, picker: $0) }
        .task { await model.computers.load() }
        .onChange(of: model.started) { _, started in
            if let started { open(started) }
        }
        .onDisappear { model.close() }
    }

    private var placeName: String {
        guard case .computer(let id) = model.place else { return Localized.text("mobile.computer_new_chat.cloud") }
        return model.rows.first { $0.id == id }.map { ComputerText.name($0.name) } ?? ""
    }

    @ViewBuilder private var computer: some View {
        switch model.access {
        case .open:
            ScrollView {
                ComputerNewChatNotices(model: model, askConsent: askConsent).padding(.horizontal)
            }
            if model.report != nil {
                ComputerNewChatChips(model: model) { picker = $0 }
                composer
            }
        case .locked:
            ContentUnavailableView {
                Label("mobile.computers.locked.title", systemImage: "lock")
            } description: {
                Text("mobile.computers.locked.text")
            } actions: {
                Button("mobile.computers.locked.unlock") { Task { await model.openComputer() } }
            }
        case .noPasscode:
            ContentUnavailableView(
                "mobile.computers.locked.title", systemImage: "lock",
                description: Text("mobile.computers.locked.no_passcode"))
        }
    }

    private var composer: some View {
        HStack(alignment: .bottom) {
            TextField("mobile.computer_chat.composer.placeholder", text: $model.text, axis: .vertical)
                .lineLimit(1...6)
                .disabled(!model.canChange)
                .accessibilityIdentifier("new-chat-text")
            if model.sending == .working || model.sending == .asking { ProgressView() }
            Button("mobile.computer_chat.composer.send") { Task { await model.send() } }
                .buttonStyle(.borderedProminent)
                .disabled(!model.canSend)
                .accessibilityIdentifier("new-chat-send")
        }
        .padding()
        .background(.bar)
    }
}

/// What the person must know before the start, and after it.
struct ComputerNewChatNotices: View {
    let model: ComputerNewChatModel
    let askConsent: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let failure = model.failure {
                Text(Localized.text(failure.textKey))
                // After these the person must pair again first.
                if failure != .removed, failure != .keyChanged {
                    Button("mobile.computers.try_again") { Task { await model.retry() } }
                }
            } else if model.report == nil {
                ProgressView("mobile.computers.connecting")
            }
            if model.sending == .unknown {
                Text("mobile.computer_new_chat.unknown")
                Button("mobile.computer_new_chat.ask_again") { Task { await model.askAgain() } }
            }
            if let problem = model.problem {
                Text(Localized.text(problem.textKey)).foregroundStyle(.red)
                if problem.earlierChat != nil {
                    Button("mobile.computer_new_chat.open_earlier") { model.openEarlierChat() }
                }
            }
            ForEach(ComputerNewChatPart.allCases.filter(model.gone.contains), id: \.self) { part in
                Text(verbatim: Localized.text(model.goneKey(part), Localized.text(part.textKey)))
            }
            if let key = model.obstacle?.textKey {
                Text(Localized.text(key)).foregroundStyle(.secondary)
            }
            if model.canCheckModels {
                Button("mobile.computer_new_chat.check_again") { Task { await model.load() } }
            }
            if model.obstacle == .noConsent { Button("mobile.consent.allow", action: askConsent) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// One choice above the composer.
struct ComputerNewChatChip: View {
    let title: LocalizedStringKey
    let value: String
    var isDisabled = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(verbatim: value).lineLimit(1)
        }
        .buttonStyle(.bordered)
        .buttonBorderShape(.capsule)
        .frame(minHeight: 44)
        .disabled(isDisabled)
        .accessibilityLabel(title)
        .accessibilityValue(Text(verbatim: value))
    }
}

struct ComputerNewChatChips: View {
    let model: ComputerNewChatModel
    let open: (ComputerNewChatPicker) -> Void

    var body: some View {
        ScrollView(.horizontal) {
            HStack {
                chip(.folder, folderName)
                if case .repository(_, let branch) = model.target {
                    chip(.branch, branch.map(ComputerText.name))
                }
                if let settings = model.settings {
                    chip(.model, model.model.map { ComputerText.name($0.name) })
                    if !model.accounts.isEmpty {
                        let account = model.accounts.first { $0.id == settings.accountID }
                        chip(.account, account.map { ComputerText.name($0.name) })
                    }
                    if model.model?.efforts.isEmpty == false {
                        chip(.effort, ComputerNewChatPickerView.effortName(settings.effort))
                    }
                    chip(.mode, settings.mode.map { Localized.text($0.textKey) })
                    if model.model?.hasFastAnswers == true {
                        toggle("mobile.computer_new_chat.fast", isOn: settings.isFast) { model.set(fast: $0) }
                    }
                    if model.model?.hasPlanMode == true {
                        toggle("mobile.computer_new_chat.plan", isOn: settings.isPlanning) {
                            model.set(planning: $0)
                        }
                    }
                }
            }
            .padding(.horizontal)
        }
        .scrollIndicators(.hidden)
        .disabled(!model.canChange)
    }

    private var folderName: String? {
        switch model.target {
        case .folder(let id): model.report?.folders.first { $0.id == id }.map { ComputerText.name($0.name) }
        case .repository(let id, _):
            model.report?.repositories.first { $0.id == id }.map { ComputerText.name($0.name) }
        case nil: nil
        }
    }

    /// Without a value the chip shows the name of the choice.
    private func chip(_ picker: ComputerNewChatPicker, _ value: String?) -> some View {
        ComputerNewChatChip(
            title: LocalizedStringKey(picker.titleKey), value: value ?? Localized.text(picker.titleKey)
        ) { open(picker) }
            .accessibilityIdentifier("new-chat-\(picker.rawValue)")
    }

    private func toggle(_ title: LocalizedStringKey, isOn: Bool, _ set: @escaping (Bool) -> Void) -> some View {
        Toggle(title, isOn: Binding(get: { isOn }, set: set))
            .toggleStyle(.button)
            .buttonBorderShape(.capsule)
            .frame(minHeight: 44)
    }
}
#endif
