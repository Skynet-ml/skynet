import SkynetCore
import SkynetUI
import SwiftUI

/// One chat of the open computer, with the transcript of the cloud chats.
struct ComputerChatScreen: View {
    let computer: ComputerChatsModel
    let chat: ComputerChat
    let consent: AIConsentModel
    /// The push that opened the chat.
    let push: ComputerPushTarget?

    @State private var prompt: AIConsentPrompt
    @State private var model: ComputerChatModel<ChatTranscript>?
    @State private var store = ChatStore(ChatModel(mirror: ChatTranscript()), isMirror: true)
    @Environment(\.dismiss) private var dismiss

    init(computer: ComputerChatsModel, chat: ComputerChat, consent: AIConsentModel, push: ComputerPushTarget? = nil) {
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
        .task {
            guard model == nil else { return }
            guard let new = computer.makeChat(chat, hasConsent: consent.isAccepted) else { return dismiss() }
            var opened = push
            new.onContent = { [store, weak new] in
                store.model.mirror($0, turnID: $1.turnID, startedAt: $1.turnStartedAt ?? .now)
                // Only the first content can say that the request of the push has an answer.
                if let notice = opened?.notice(for: $1) { new?.notice = notice }
                opened = nil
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
