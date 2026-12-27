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
    var photoNames = ChatPhotoNames()
    private let openedID: String?

    init(id: String?, _ model: ChatModel, client: ChatClient, history: ChatHistoryClient) {
        let composer = ChatComposer(
            chat: model, client: client, locale: { Bundle.main.preferredLocalizations.first ?? "en" })
        openedID = id
        chat = ChatStore(model)
        input = ChatComposerStore(composer)
        setup = ChatSetupStore(ChatSetupModel(client: history))
        chat.onSendAgain = { Task { await composer.sendLastAgain() } }
    }

    /// Nil for a new chat until the server stored its first message.
    var id: String? { chat.page.conversationID ?? openedID }
    var composer: ChatComposer { input.composer }

    /// What the composer lets the person do. It depends on the draft and on the chat, so a view that reads it here
    /// follows both.
    func read<Value>(_ value: (ChatComposer) -> Value) -> Value {
        _ = (input.state, chat.page)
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
    private let onTurnAccepted: () -> Void
    private var pages: [ChatPageStore] = []

    init(
        host: URL, connection: any ChatRequestSender & EventStreamConnection,
        onTurnAccepted: @escaping () -> Void = {}
    ) {
        self.onTurnAccepted = onTurnAccepted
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

    private func page(_ id: String?, _ make: () -> ChatModel) -> ChatPageStore {
        pages.removeAll { !$0.composer.holdsWork }
        if let page = pages.first(where: { $0.id == id }) { return page }
        let page = ChatPageStore(id: id, make(), client: client, history: history)
        page.composer.onTurnAccepted = onTurnAccepted
        pages.append(page)
        return page
    }

    private func source(_ id: String) -> any ChatSource {
        CloudChatSource(conversationID: id, history: history, client: client)
    }
}
