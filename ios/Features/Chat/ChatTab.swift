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
    @State private var path: [ChatTabPage] = []
    @State private var pairing: AddComputerModel?
    /// The push that opened the computer chat on the screen.
    @State private var openedPush: ComputerPushTarget?
    @State private var isNotPaired = false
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
                path = [.computer]
            }
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        SkynetButton(icon: .notePencil, label: Localized.text("mobile.chat.untitled")) {
                            open(pages.newChat())
                        }
                        .accessibilityIdentifier("new-chat")
                    }
                }
                .navigationDestination(for: ChatTabPage.self) { screen($0) }
                .sheet(item: $pairing, onDismiss: pairedAgain) { AddComputerView(model: $0) }
                .closesForNewScreen(Binding(get: { pairing != nil }, set: { if !$0 { pairing = nil } }))
        }
        .environment(\.setupConnection, session.setupConnection)
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            list.model.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: ChatOpener.shared.request, initial: true) {
            guard let id = ChatOpener.shared.take(for: session.account) else { return }
            open(pages.chat(id))
        }
        .onChange(of: session.computerPush.screen, initial: true) { _, screen in show(screen) }
        .onChange(of: path.isEmpty) { _, isEmpty in
            guard isEmpty else { return }
            // The person left the computer before the unlock, so a later unlock must not open the chat.
            session.computerPush.close()
            openedPush = nil
        }
        .alert("mobile.computers.not_paired", isPresented: $isNotPaired) {
            Button("mobile.computers.close", role: .cancel) {}
        } message: {
            Text(Localized.text(RelayFailure.removed.textKey))
        }
    }

    @ViewBuilder private func screen(_ page: ChatTabPage) -> some View {
        switch page {
        case .chat(let page):
            ChatPageView(page: page, session: session)
                // Another chat at the same place starts its own work.
                .id(page)
        case .computer:
            if let computer = session.computers.current {
                ComputerChatsView(model: computer) {
                    pairing = session.computers.makeAddModel(replacing: computer.computer.id)
                }
                // A push can put another computer at the same place.
                .id(ObjectIdentifier(computer))
            }
        case .computerChat(let chat):
            if let computer = session.computers.current {
                ComputerChatScreen(
                    computer: computer, chat: chat, consent: session.consent,
                    push: openedPush?.chatID == chat.id ? openedPush : nil)
                    // A push can put another chat at the same place.
                    .id(ComputerChatPlace(computer: ObjectIdentifier(computer), chatID: chat.id))
            }
        }
    }

    private func open(_ page: ChatPageStore) {
        session.computerPush.close()
        path = [.chat(page)]
    }

    /// Shows what a tap on a push of a computer opens.
    private func show(_ screen: ComputerPushRoute.Screen?) {
        guard let screen else { return }
        if case .chat(let target) = screen { openedPush = target }
        if screen == .notPaired { isNotPaired = true }
        path = session.computerPush.show(screen, over: path)
    }

    /// The saved pairing closed the old model of the computer.
    private func pairedAgain() {
        if session.computers.current == nil { path = [] }
        Task { await session.computers.load() }
    }
}

/// A page above the list of the Chat tab.
enum ChatTabPage: Hashable {
    case chat(ChatPageStore)
    /// The computer that is open, `ComputersModel.current`.
    case computer
    /// A chat of that computer.
    case computerChat(ComputerChat)
}

/// The identity of a computer chat on the screen.
private struct ComputerChatPlace: Hashable {
    let computer: ObjectIdentifier
    let chatID: String
}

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
