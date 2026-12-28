import Accessibility
import SkynetCore
import SkynetUI
import SwiftUI

/// The row in the Account tab that opens the provider keys.
struct ProviderKeysRow: View {
    let session: AppSession
    @State private var isOpen = false

    var body: some View {
        SkynetListRow(Localized.text("mobile.provider_keys.title"), icon: .key) { isOpen = true }
            .accessibilityIdentifier("provider-keys")
            .navigationDestination(isPresented: $isOpen) {
                ProviderKeysView(model: session.keys)
            }
    }
}

/// Lists the saved keys, with a test and a deletion for each one.
struct ProviderKeysView: View {
    let model: ProviderKeysModel

    private enum Question {
        case test, delete
    }

    /// It keeps its value after the answer, because the alert still shows the text while it closes.
    @State private var asked: (question: Question, key: ProviderKey)?
    @State private var isAsking = false
    @State private var isAddOpen = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: SpacingTokens.lg) {
                SkynetText(Localized.text("mobile.provider_keys.intro"), color: ColorTokens.text2)
                if let notice = model.state.notice { NoticeBanner(notice: notice) { model.flow.closeNotice() } }
                if let failure = model.state.loadFailure {
                    StepFailure(textKey: failure.textKey)
                    SkynetButton(Localized.text("mobile.common.retry"), kind: .secondary) {
                        Task { await model.flow.load() }
                    }
                }
                if let keys = model.state.keys {
                    if keys.isEmpty {
                        SkynetEmptyState(icon: .key, title: Localized.text("mobile.provider_keys.empty"))
                    }
                    ForEach(keys) { key in
                        KeyCard(
                            key: key,
                            isBusy: model.state.busy.contains(key.id),
                            test: { ask(.test, key) },
                            delete: { ask(.delete, key) }
                        )
                        Divider()
                    }
                } else if model.state.loadFailure == nil {
                    WorkingIndicator().frame(maxWidth: .infinity)
                }
                SkynetButton(Localized.text("mobile.provider_keys.add")) {
                    model.flow.beginAdd()
                    isAddOpen = true
                }
                .accessibilityIdentifier("add-provider-key")
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(SpacingTokens.lg)
        }
        .background(ColorTokens.background.color)
        .navigationTitle(Localized.text("mobile.provider_keys.title"))
        .navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.flow.load() }
        .task { await model.flow.load() }
        // The chats share the model, so the notice of this visit must not wait for the next one.
        .onDisappear { model.flow.closeNotice() }
        .alert(questionTitle, isPresented: $isAsking, presenting: asked) { asked in
            switch asked.question {
            case .test:
                Button(Localized.text("mobile.provider_keys.test")) {
                    Task { await model.flow.test(asked.key.id) }
                }
            case .delete:
                Button(Localized.text("mobile.provider_keys.delete"), role: .destructive) {
                    Task { await model.flow.delete(asked.key.id) }
                }
            }
            Button(Localized.text("mobile.common.cancel"), role: .cancel) {}
        } message: { asked in
            Text(verbatim: questionText(asked.question, asked.key))
        }
        .closesForNewScreen($isAsking)
        .sheet(isPresented: $isAddOpen) { ProviderKeyAddView(model: model) }
        .closesForNewScreen($isAddOpen)
        .hiddenInAppSwitcher()
    }

    private func ask(_ question: Question, _ key: ProviderKey) {
        asked = (question, key)
        isAsking = true
    }

    private var questionTitle: String {
        Localized.text(
            asked?.question == .delete ? "mobile.provider_keys.delete_question" : "mobile.provider_keys.test_question")
    }

    private func questionText(_ question: Question, _ key: ProviderKey) -> String {
        switch question {
        case .test: Localized.text("mobile.provider_keys.test_text", key.name)
        case .delete: Localized.text("mobile.provider_keys.delete_text", key.name)
        }
    }
}

private struct KeyCard: View {
    let key: ProviderKey
    let isBusy: Bool
    let test: () -> Void
    let delete: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            SkynetListRow(key.name, detail: detail, value: Localized.text(key.state.textKey), icon: .key)
            if key.state == .failed {
                SkynetBanner(Localized.text("mobile.provider_keys.failed_text"), kind: .error)
            }
            // Side by side, large text leaves no room for both buttons.
            ViewThatFits(in: .horizontal) {
                HStack(spacing: SpacingTokens.lg) { buttons }
                VStack(alignment: .leading, spacing: 0) { buttons }
            }
            .disabled(isBusy)
        }
    }

    @ViewBuilder private var buttons: some View {
        button("mobile.provider_keys.test", action: test)
        button("mobile.provider_keys.delete", action: delete)
        if isBusy { ProgressView().accessibilityLabel(Localized.text("mobile.common.loading")) }
    }

    private func button(_ textKey: String, action: @escaping () -> Void) -> some View {
        SkynetButton(Localized.text(textKey), kind: .plain, action: action)
            // Each key has the same two buttons, so VoiceOver also reads which key.
            .accessibilityLabel([Localized.text(textKey), key.name, detail].compactMap(\.self).joined(separator: ", "))
    }

    /// Two lines, because the label can have another direction than the text.
    private var detail: String? {
        let ending = key.last4.isEmpty ? nil : Localized.text("mobile.provider_keys.ends_in", key.last4)
        let lines = [key.label, ending].compactMap(\.self).filter { !$0.isEmpty }
        return lines.isEmpty ? nil : lines.joined(separator: "\n")
    }
}

/// What the last action did. VoiceOver reads it when it appears.
private struct NoticeBanner: View {
    let notice: ProviderKeyNotice
    let close: () -> Void

    var body: some View {
        SkynetBanner(text, kind: kind, onClose: close)
            .onChange(of: text, initial: true) { AccessibilityNotification.Announcement(text).post() }
    }

    private var text: String { Localized.text(notice.textKey) }

    private var kind: BannerKind {
        switch notice {
        case .added, .works: .success
        case .addIsUnknown: .warning
        case .failed: .error
        }
    }
}
