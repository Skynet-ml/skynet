import SkynetCore
import SkynetUI
import SwiftUI

/// One use of the "New chat" sheet. Cloud and the computers share the draft of `page`, the new cloud chat.
struct NewChat: Identifiable {
    let model: ComputerNewChatModel
    let page: ChatPageStore
    /// The computer whose page is open. Nothing starts in the cloud.
    var computerID: String?

    var id: ObjectIdentifier { ObjectIdentifier(model) }

    @MainActor init(session: AppSession, page: ChatPageStore, computerID: String? = nil) {
        let computers = session.computers
        model = ComputerNewChatModel(
            computers: computers, hasConsent: session.consent.isAccepted,
            language: Bundle.main.preferredLocalizations.first ?? "en"
        ) { computers.newChat(on: $0) }
        model.text = page.input.state.text
        self.page = page
        self.computerID = computerID
    }
}

/// The "New chat" sheet of the app. It asks for the consent as the chats do.
struct NewChatSheet: View {
    let chat: NewChat
    let session: AppSession
    let open: (ComputerNewChatModel.Started) -> Void
    /// The server stored the first message of the cloud chat.
    let openCloud: () -> Void
    @State private var prompt: AIConsentPrompt

    init(
        chat: NewChat, session: AppSession, open: @escaping (ComputerNewChatModel.Started) -> Void,
        openCloud: @escaping () -> Void
    ) {
        self.chat = chat
        self.session = session
        self.open = open
        self.openCloud = openCloud
        _prompt = State(initialValue: AIConsentPrompt(model: session.consent))
    }

    private var model: ComputerNewChatModel { chat.model }
    private var consent: AIConsentModel { session.consent }

    var body: some View {
        ComputerNewChatView(model: model, open: open) {
            Task { _ = await prompt.requireConsent() }
        } cloud: { _ in
            ChatPageView(page: chat.page, session: session)
        }
        .aiConsentSheet(prompt)
        .onChange(of: model.text) { _, text in
            // The end of the sheet clears its text. The draft must stay for the next time.
            if !model.isClosed, chat.page.input.state.text != text { chat.page.composer.setText(text) }
        }
        .onChange(of: chat.page.input.state.text) { _, text in
            if model.text != text { model.text = text }
        }
        .onChange(of: chat.page.id) { _, id in
            if id != nil { openCloud() }
        }
        .onChange(of: consent.status) { model.hasConsent = consent.isAccepted }
        .onChange(of: model.hasConsent) { _, hasConsent in
            // The computer or the server refused the start, so the last known choice is old.
            guard !hasConsent, consent.isAccepted else { return }
            consent.wasRefused()
            Task { await consent.load() }
        }
        .task {
            if let id = chat.computerID { await model.start(on: id) }
        }
        .task {
            if !consent.isAccepted { await consent.load() }
        }
    }
}
