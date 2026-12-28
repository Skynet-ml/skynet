import Observation
import SkynetCore

extension AppSession {
    /// Shows one chat in the Chat tab. For a notification that the person tapped.
    func openChat(_ id: String) {
        ChatOpener.shared.open(id, for: account)
        tab = .chat
    }
}

/// Keeps the chat to open until the Chat tab takes it. The tab can be not built yet when the request comes.
@MainActor @Observable
final class ChatOpener {
    struct Request: Equatable {
        let chatID: String
        let account: SessionAccount
    }

    static let shared = ChatOpener()

    private(set) var request: Request?

    func open(_ chatID: String, for account: SessionAccount) {
        request = Request(chatID: chatID, account: account)
    }

    /// Returns the chat one time. A request of an earlier sign-in is forgotten.
    func take(for account: SessionAccount) -> String? {
        guard let request else { return nil }
        self.request = nil
        return request.account == account ? request.chatID : nil
    }
}
