import Foundation
import Observation
import SkynetCore

/// Lets SwiftUI follow a `ChatComposer`.
@MainActor @Observable
final class ChatComposerStore {
    private(set) var state: ChatComposer.State
    @ObservationIgnored let composer: ChatComposer

    init(_ composer: ChatComposer) {
        self.composer = composer
        state = composer.state
        composer.onChange = { [weak self] in self?.state = $0 }
    }
}

/// Lets SwiftUI follow a `ChatSetupModel`.
@MainActor @Observable
final class ChatSetupStore {
    private(set) var state: ChatSetupModel.State
    @ObservationIgnored let model: ChatSetupModel

    init(_ model: ChatSetupModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}

/// One chat that the person opened, or a new one.
@MainActor
final class ChatPageStore: Hashable {
    let chat: ChatStore
    let input: ChatComposerStore
    let setup: ChatSetupStore
    let keys: ProviderKeysModel?
    private let openedID: String?

    init(
        id: String?, _ model: ChatModel, client: ChatClient, history: ChatHistoryClient, keys: ProviderKeysModel?
    ) {
        let composer = ChatComposer(
            chat: model, client: client, locale: { Bundle.main.preferredLocalizations.first ?? "en" },
            keys: { keys?.state.keys })
        self.keys = keys
        openedID = id
        chat = ChatStore(model)
        input = ChatComposerStore(composer)
        setup = ChatSetupStore(ChatSetupModel(client: history))
        chat.onSendAgain = { Task { await composer.sendLastAgain() } }
    }

    /// Nil for a new chat until the server stored its first message.
    var id: String? { chat.page.conversationID ?? openedID }
    var composer: ChatComposer { input.composer }

    /// What the composer lets the person do. It depends on the draft, on the chat and on the saved keys, so a view
    /// that reads it here follows all three.
    func read<Value>(_ value: (ChatComposer) -> Value) -> Value {
        _ = (input.state, chat.page, keys?.state.keys)
        return value(composer)
    }

    nonisolated static func == (left: ChatPageStore, right: ChatPageStore) -> Bool { left === right }
    nonisolated func hash(into hasher: inout Hasher) { hasher.combine(ObjectIdentifier(self)) }
}

/// Opens chats. A chat whose draft or running turn only this phone knows stays here when its page closes.
@MainActor
final class ChatPages {
    /// SKY-1714: set it to true when the live server starts one turn for one `client_turn_id`, and not before.
    /// Until then, a repeated send can start a second paid turn.
    private static let serverKnowsRepeatedSends = false

    private let history: ChatHistoryClient
    private let client: ChatClient
    private let keys: ProviderKeysModel?
    private let account: SessionAccount?
    private var pages: [ChatPageStore] = []
    /// The new chats of run setups. The Chat tab does not offer them as its own new chat.
    private var setupPages: Set<ChatPageStore> = []
    /// The chat of the setup on the screen. It stays here also between two turns.
    private var openSetup: ChatPageStore?
    /// The picks on a key, by the chat's id. A chat that opens again must not go to Skynet credit without a word.
    private var keyPicks: [String: ChatModelChoice] = [:]

    init(
        host: URL, connection: any ChatRequestSender & EventStreamConnection, keys: ProviderKeysModel? = nil,
        account: SessionAccount? = nil
    ) {
        self.keys = keys
        self.account = account
        history = ChatHistoryClient(host: host, sender: connection)
        client = ChatClient(
            host: host, streams: connection, sender: connection, repeatsSends: Self.serverKnowsRepeatedSends)
    }

    func chat(_ id: String) -> ChatPageStore {
        page(id) { ChatModel(source: source(id)) }
    }

    /// The new chat that the person did not send yet, or another one.
    func newChat() -> ChatPageStore {
        page(nil) { ChatModel(newChat: source) }
    }

    /// A new chat for a run setup. It never takes over a draft of the Chat tab.
    func newSetupChat() -> ChatPageStore {
        let page = ChatPageStore(id: nil, ChatModel(newChat: source), client: client, history: history, keys: keys)
        pages.append(page)
        setupPages.insert(page)
        openSetup = page
        return page
    }

    /// The chat of a setup that already exists.
    func setupChat(_ id: String) -> ChatPageStore {
        let page = chat(id)
        openSetup = page
        return page
    }

    /// The setup left its chat. The chat stays for the Chat tab while its first message is on its way or its turn runs.
    func leaveSetupChat(_ page: ChatPageStore) {
        openSetup = nil
        guard page.id == nil, !page.input.state.isSending else { return }
        setupPages.remove(page)
        pages.removeAll { $0 == page }
    }

    private func page(_ id: String?, _ make: () -> ChatModel) -> ChatPageStore {
        for page in pages {
            guard let id = page.id else { continue }
            let model = page.input.state.model
            keyPicks[id] = model?.keyProvider == nil ? nil : model
        }
        pages.removeAll { !$0.composer.holdsWork && $0 != openSetup }
        if let page = pages.first(where: { $0.id == id && (id != nil || !setupPages.contains($0)) }) { return page }
        let page = ChatPageStore(id: id, make(), client: client, history: history, keys: keys)
        if let pick = id.flatMap({ keyPicks[$0] }) { page.composer.setModel(pick) }
        pages.append(page)
        return page
    }

    private func source(_ id: String) -> any ChatSource {
        CloudChatSource(conversationID: id, history: history, client: client)
    }
}

extension ChatPages {
    // Weak: the tabs of the signed-in person hold it, so it goes with them on a sign-out.
    private static weak var shared: ChatPages?

    /// The chats of this sign-in. The Chat tab and the run setup share them, so that the Chat tab can stop a turn
    /// that a setup started.
    static func of(_ session: AppSession) -> ChatPages {
        if let shared, shared.account == session.account { return shared }
        let host = AppConfiguration.current.apiBaseURL
        let pages = ChatPages(
            host: host, connection: ChatRoot.connection(session, host), keys: session.keys, account: session.account)
        shared = pages
        return pages
    }
}
