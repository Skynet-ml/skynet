import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The root of the Chat tab: the chats in the cloud, and the computers of the person.
struct ChatTab: View {
    let session: AppSession

    var body: some View {
        // The account's id is new with each sign-in, so no store, page or row lives on into the next one.
        ChatRoot(session: session).id(session.account)
    }
}

struct ChatRoot: View {
    private let session: AppSession
    @State private var list: ChatListStore
    @State private var pages: ChatPages
    @State private var path = NavigationPath()
    @State private var pairing: AddComputerModel?
    @State private var newChat: NewChat?
    /// What the sheet opens. It waits for the end of the sheet, because the page of a cloud chat stops there.
    @State private var next: NavigationPath?
    @Environment(Connectivity.self) private var connectivity

    // It has no account: each call brings its own token.
    private static let streams = URLSessionEventStreamConnection()

    init(session: AppSession) {
        let host = AppConfiguration.current.apiBaseURL
        let connection = Self.connection(session, host)
        self.session = session
        _list = State(
            initialValue: ChatListStore(ChatListModel(client: ChatHistoryClient(host: host, sender: connection))))
        _pages = State(initialValue: ChatPages.of(session))
    }

    static func connection(
        _ session: AppSession, _ host: URL
    ) -> any ChatRequestSender & EventStreamConnection {
        #if DEVELOPMENT
        if let fake = ChatFakeServer.launched { return fake }
        #endif
        return SignedInChatConnection(client: session.client, streams: streams, baseURL: host)
    }

    var body: some View {
        NavigationStack(path: $path) {
            ChatListScreen(store: list, balance: session.balance, computers: session.computers) {
                open(pages.chat($0.id))
            } onOpenComputer: {
                path = NavigationPath([ComputerPage()])
            }
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        SkynetButton(icon: .notePencil, label: Localized.text("mobile.chat.untitled")) {
                            startNewChat()
                        }
                        .accessibilityIdentifier("new-chat")
                    }
                }
                .navigationDestination(for: ChatPageStore.self) { page in
                    ChatPageView(page: page, session: session)
                        // Another chat at the same place starts its own work.
                        .id(page)
                }
                .navigationDestination(for: ComputerPage.self) { _ in
                    if let computer = session.computers.current {
                        ComputerChatsView(model: computer) {
                            pairing = session.computers.makeAddModel(replacing: computer.computer.id)
                        } newChat: {
                            newChat = NewChat(
                                session: session, page: pages.newChat(), computerID: computer.computer.id)
                        }
                    }
                }
                .navigationDestination(for: ComputerChat.self) { chat in
                    if let computer = session.computers.current {
                        ComputerChatScreen(computer: computer, chat: chat, consent: session.consent)
                    }
                }
                .sheet(item: $pairing, onDismiss: pairedAgain) { AddComputerView(model: $0) }
                .closesForNewScreen(Binding(get: { pairing != nil }, set: { if !$0 { pairing = nil } }))
                .sheet(item: $newChat, onDismiss: leftNewChat) { chat in
                    NewChatSheet(chat: chat, session: session) {
                        open($0, from: chat)
                    } openCloud: {
                        next = NavigationPath([chat.page])
                        newChat = nil
                    }
                }
                .closesForNewScreen(Binding(get: { newChat != nil }, set: { if !$0 { newChat = nil } }))
        }
        .environment(\.setupConnection, session.setupConnection)
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            list.model.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: ChatOpener.shared.request, initial: true) {
            guard let id = ChatOpener.shared.take(for: session.account) else { return }
            open(pages.chat(id))
        }
    }

    private func open(_ page: ChatPageStore) { path = NavigationPath([page]) }

    private func startNewChat() {
        if session.computers.hasPairing {
            newChat = NewChat(session: session, page: pages.newChat())
        } else {
            open(pages.newChat())
        }
    }

    private func open(_ started: ComputerNewChatModel.Started, from chat: NewChat) {
        // The computer has the text now. Only a newer text is still in the sheet.
        chat.page.composer.setText(chat.model.text)
        let title = session.computers.current?.chats?.first { $0.id == started.chatID }?.title
        var path = NavigationPath([ComputerPage()])
        path.append(
            ComputerChat(
                id: started.chatID, title: title ?? Localized.text("mobile.chat.untitled"), mark: nil))
        next = path
        newChat = nil
    }

    private func leftNewChat() {
        if let next { path = next } else if session.computers.current == nil { path = NavigationPath() }
        next = nil
    }

    /// The saved pairing closed the old model of the computer.
    private func pairedAgain() {
        if session.computers.current == nil { path = NavigationPath() }
        Task { await session.computers.load() }
    }
}

/// The page of the computer that is open, `ComputersModel.current`.
private struct ComputerPage: Hashable {}

/// One chat: its transcript, with the composer below it.
struct ChatPageView: View {
    let page: ChatPageStore
    let session: AppSession
    @Environment(Connectivity.self) private var connectivity

    var body: some View {
        if let consent = page.consent {
            screen.aiConsentSheet(consent)
        } else {
            screen
        }
    }

    private var screen: some View {
        ChatTranscriptScreen(store: page.chat) {
            if page.chat.page.phase == .ready {
                // The transcript gives its room to a card that needs an answer.
                ChatComposerView(page: page).layoutPriority(1)
            }
        }
        .contentReportSheet(Bindable(page.chat).reportTarget, client: session.client)
        .notificationTarget(page.id.map(PushTarget.chat), in: session)
        .chatWhileOnScreen(start: { page.composer.start() }, stop: { page.composer.stop() })
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            page.composer.chat.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: page.input.state.notice) { _, notice in
            if notice == .emptyBalance { Task { await session.balance.load() } }
            if notice?.isAboutKey == true { Task { await page.keys?.flow.load() } }
        }
        .task(id: page.input.state.model?.keyProvider) {
            if page.input.state.model?.keyProvider != nil { await page.keys?.flow.load() }
        }
    }
}
