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

private struct ChatRoot: View {
    private let session: AppSession
    @State private var list: ChatListStore
    @State private var pages: ChatPages
    @State private var path: [ChatPageStore] = []
    @Environment(Connectivity.self) private var connectivity

    // It has no account: each call brings its own token.
    private static let streams = URLSessionEventStreamConnection()

    init(session: AppSession) {
        let host = AppConfiguration.current.apiBaseURL
        let connection = Self.connection(session, host)
        self.session = session
        _list = State(
            initialValue: ChatListStore(ChatListModel(client: ChatHistoryClient(host: host, sender: connection))))
        _pages = State(initialValue: ChatPages(host: host, connection: connection, keys: session.keys))
    }

    private static func connection(
        _ session: AppSession, _ host: URL
    ) -> any ChatRequestSender & EventStreamConnection {
        #if DEVELOPMENT
        if let fake = ChatFakeServer.launched { return fake }
        #endif
        return SignedInChatConnection(client: session.client, streams: streams, baseURL: host)
    }

    var body: some View {
        NavigationStack(path: $path) {
            ChatListScreen(store: list, balance: session.balance) { path = [pages.chat($0.id)] }
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        SkynetButton(icon: .notePencil, label: Localized.text("mobile.chat.untitled")) {
                            path = [pages.newChat()]
                        }
                        .accessibilityIdentifier("new-chat")
                    }
                }
                .navigationDestination(for: ChatPageStore.self) { page in
                    ChatPageView(page: page, balance: session.balance)
                        // Another chat at the same place starts its own work.
                        .id(page)
                }
        }
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            list.model.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: ChatOpener.shared.request, initial: true) {
            guard let id = ChatOpener.shared.take(for: session.account) else { return }
            path = [pages.chat(id)]
        }
    }
}

/// One chat: its transcript, with the composer below it.
private struct ChatPageView: View {
    let page: ChatPageStore
    let balance: BalanceModel
    @Environment(Connectivity.self) private var connectivity

    var body: some View {
        ChatTranscriptScreen(store: page.chat) {
            if page.chat.page.phase == .ready {
                // The transcript gives its room to a card that needs an answer.
                ChatComposerView(page: page).layoutPriority(1)
            }
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                if page.id != nil { menu }
            }
        }
        .chatWhileOnScreen(start: { page.composer.start() }, stop: { page.composer.stop() })
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            page.composer.chat.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: page.input.state.notice) { _, notice in
            if notice == .emptyBalance { Task { await balance.load() } }
            if notice?.isAboutKey == true { Task { await page.keys?.flow.load() } }
        }
        .task(id: page.input.state.model?.keyProvider) {
            if page.input.state.model?.keyProvider != nil { await page.keys?.flow.load() }
        }
    }

    private var menu: some View {
        Menu {
            Button {
                Task { await page.composer.compact() }
            } label: {
                Text(verbatim: Localized.text("mobile.composer.compact.action"))
            }
            .disabled(!page.read(\.canCompact))
        } label: {
            SkynetIcon(.dotsThreeCircle, label: Localized.text("mobile.composer.more"))
                .foregroundStyle(ColorTokens.text2.color)
                .frame(minWidth: TouchTarget.minimum, minHeight: TouchTarget.minimum)
        }
    }
}
