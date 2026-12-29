import SkynetCore
import SkynetUI
import SwiftUI

/// One chat of the open computer, with the transcript of the cloud chats.
struct ComputerChatScreen: View {
    let computer: ComputerChatsModel
    let chat: ComputerChat
    let consent: AIConsentModel
    /// It knows the push that opened the chat.
    let push: ComputerPushRoute?

    @State private var prompt: AIConsentPrompt
    @State private var model: ComputerChatModel<ChatTranscript>?
    @State private var store = ChatStore(ChatModel(mirror: ChatTranscript()), isMirror: true)
    @Environment(\.dismiss) private var dismiss

    init(computer: ComputerChatsModel, chat: ComputerChat, consent: AIConsentModel, push: ComputerPushRoute? = nil) {
        self.computer = computer
        self.chat = chat
        self.consent = consent
        self.push = push
        _prompt = State(initialValue: AIConsentPrompt(model: consent))
    }

    var body: some View {
        Group {
            if let model {
                ComputerChatView(model: model) {
                    Task { _ = await prompt.requireConsent() }
                } transcript: { _, report in
                    ComputerTranscript(store: store, report: report)
                }
                .onChange(of: model.panels.answerFolder, initial: true) { _, folder in
                    store.answerFolder = folder ?? ""
                    store.onOpenFile = folder.map { _ in { [panels = model.panels] in panels.open(.files, item: $0) } }
                }
                .onChange(of: consent.status) { model.hasConsent = consent.isAccepted }
                .onChange(of: model.hasConsent) { _, hasConsent in
                    // The computer or the server refused a text, so the last known choice is old.
                    guard !hasConsent, consent.isAccepted else { return }
                    consent.wasRefused()
                    Task { await consent.load() }
                }
                .onChange(of: model.isClosed) { dismiss() }
            } else {
                Color.clear
            }
        }
        .aiConsentSheet(prompt)
        .task { [computer, push] in
            guard model == nil else { return }
            guard let new = computer.makeChat(chat, hasConsent: consent.isAccepted) else { return dismiss() }
            new.onContent = { [store, chat, weak computer, weak new, weak push] in
                store.model.mirror($0, turnID: $1.turnID, startedAt: $1.turnStartedAt ?? .now)
                if let computer, let notice = push?.notice(for: $1, in: chat.id, of: computer) { new?.notice = notice }
            }
            model = new
            if !consent.isAccepted { await consent.load() }
        }
    }
}

private struct ComputerTranscript: View {
    @Bindable var store: ChatStore
    let report: (String) -> Void

    var body: some View {
        ChatFeedList(store: store)
            .skynetSheet(store.detail?.title ?? "", isPresented: $store.showsDetail) { ChatDetail(store: store) }
            .onChange(of: store.mailReport) { _, answerID in
                guard let answerID else { return }
                store.mailReport = nil
                report(answerID)
            }
    }
}
