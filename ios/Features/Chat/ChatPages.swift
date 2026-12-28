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
    /// Asks for the consent on this page. Nil asks nothing.
    let consent: AIConsentPrompt?
    var photoNames = ChatPhotoNames()
    private let openedID: String?

    init(
        id: String?, _ model: ChatModel, client: ChatClient, history: ChatHistoryClient, keys: ProviderKeysModel?,
        consent: AIConsentPrompt?
    ) {
        let composer = ChatComposer(
            chat: model, client: client, locale: { Bundle.main.preferredLocalizations.first ?? "en" },
            keys: { keys?.state.keys })
        self.keys = keys
        self.consent = consent
        openedID = id
        chat = ChatStore(model)
        input = ChatComposerStore(composer)
        setup = ChatSetupStore(ChatSetupModel(client: history))
        chat.onSendAgain = { Task { await composer.sendLastAgain() } }
        if let consent {
            composer.requireConsent = { await consent.requireConsent(wasRefused: $0) }
        }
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
    private let history: ChatHistoryClient
    private let client: ChatClient
    private let keys: ProviderKeysModel?
    private let account: SessionAccount?
    private let consent: AIConsentModel?
    private let onTurnAccepted: () -> Void
    private var pages: [ChatPageStore] = []
    /// The new chats of run setups. The Chat tab does not offer them as its own new chat.
    private var setupPages: Set<ChatPageStore> = []
    /// The chat of the setup on the screen. It stays here also between two turns.
    private var openSetup: ChatPageStore?
    /// The person's picks, by the chat's id. A chat that opens again must not change who pays without a word.
    private var picks: [String: ChatModelPick] = [:]

    init(
        host: URL, connection: any ChatRequestSender & EventStreamConnection, keys: ProviderKeysModel? = nil,
        account: SessionAccount? = nil, consent: AIConsentModel? = nil,
        onTurnAccepted: @escaping () -> Void = {}
    ) {
        self.keys = keys
        self.account = account
        self.consent = consent
        self.onTurnAccepted = onTurnAccepted
        history = ChatHistoryClient(host: host, sender: connection)
        client = ChatClient(host: host, streams: connection, sender: connection)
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
        let page = ChatPageStore(
            id: nil, ChatModel(newChat: source), client: client, history: history, keys: keys,
            consent: consent.map { AIConsentPrompt(model: $0) })
        page.composer.onTurnAccepted = onTurnAccepted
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
            if let id = page.id { picks[id] = page.composer.pick }
        }
        pages.removeAll { !$0.composer.holdsWork && $0 != openSetup }
        setupPages.formIntersection(pages)
        if let page = pages.first(where: { $0.id == id && (id != nil || !setupPages.contains($0)) }) { return page }
        let page = ChatPageStore(
            id: id, make(), client: client, history: history, keys: keys,
            consent: consent.map { AIConsentPrompt(model: $0) })
        if let pick = id.flatMap({ picks[$0] }) { page.composer.restore(pick) }
        page.composer.onTurnAccepted = onTurnAccepted
        pages.append(page)
        return page
    }

    /// A model keeps it, so it must not hold these pages: they would stay after the sign-out.
    private var source: (String) -> any ChatSource {
        { [history, client] id in CloudChatSource(conversationID: id, history: history, client: client) }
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
            host: host, connection: ChatRoot.connection(session, host), keys: session.keys, account: session.account,
            consent: session.consent, onTurnAccepted: { [weak session] in session?.chatTurnStarted() })
        shared = pages
        return pages
    }
}
