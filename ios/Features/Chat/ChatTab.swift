import SkynetCore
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
    private let connection: SignedInChatConnection
    @State private var list: ChatListStore
    @State private var path: [ChatRoute] = []
    @Environment(Connectivity.self) private var connectivity

    // It has no account: each call brings its own token.
    private static let streams = URLSessionEventStreamConnection()

    init(session: AppSession) {
        let host = AppConfiguration.current.apiBaseURL
        let connection = SignedInChatConnection(client: session.client, streams: Self.streams, baseURL: host)
        self.session = session
        self.connection = connection
        _list = State(
            initialValue: ChatListStore(ChatListModel(client: ChatHistoryClient(host: host, sender: connection))))
    }

    var body: some View {
        NavigationStack(path: $path) {
            ChatListScreen(store: list, balance: session.balance) { path = [ChatRoute(id: $0.id)] }
                .navigationDestination(for: ChatRoute.self) { route in
                    ChatPageView(chatID: route.id, connection: connection)
                        // Another chat at the same place gets its own store.
                        .id(route)
                }
        }
        .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
            list.model.networkChanged(isOnline: !isOffline)
        }
        .onChange(of: ChatOpener.shared.request, initial: true) {
            guard let id = ChatOpener.shared.take(for: session.account) else { return }
            path = [ChatRoute(id: id)]
        }
    }
}

private struct ChatRoute: Hashable {
    let id: String
}

/// Keeps the store of one opened chat for as long as its page is open.
private struct ChatPageView: View {
    @State private var store: ChatStore
    @Environment(Connectivity.self) private var connectivity

    init(chatID: String, connection: SignedInChatConnection) {
        let host = AppConfiguration.current.apiBaseURL
        let source = CloudChatSource(
            conversationID: chatID, history: ChatHistoryClient(host: host, sender: connection),
            client: ChatClient(host: host, streams: connection, sender: connection))
        _store = State(initialValue: ChatStore(ChatModel(source: source)))
    }

    var body: some View {
        ChatTranscriptScreen(store: store)
            .onChange(of: connectivity.isOffline, initial: true) { _, isOffline in
                store.model.networkChanged(isOnline: !isOffline)
            }
    }
}
