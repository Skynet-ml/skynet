import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct ChatStoreTests {
    /// Answers each request with the same JSON, or with no answer.
    private struct FixedServer: ChatRequestSender {
        let json: String?

        func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
            guard let json else { throw URLError(.notConnectedToInternet) }
            return (200, Data(json.utf8))
        }
    }

    private struct FixedSource: ChatSource {
        let page: ChatPage

        func load(limit: Int, before: Int?) async throws -> ChatPage { page }

        func follow(turnID: String, after place: String?) -> AsyncThrowingStream<ChatUpdate, any Error> {
            AsyncThrowingStream { $0.finish() }
        }
    }

    private func list(_ json: String?) -> ChatListStore {
        let host = URL(string: "https://api.example.com")!
        return ChatListStore(ChatListModel(client: ChatHistoryClient(host: host, sender: FixedServer(json: json))))
    }

    @Test func theListStoreFollowsItsModel() async {
        let store = list(#"[{"id":"c1","title":"One","activity":"working"}]"#)
        #expect(store.state.content == .loading)
        await store.model.refresh()
        #expect(store.state.chats.map(\.shownTitle) == ["One"])
        #expect(store.state.chats.map(\.activity) == [.working])
    }

    @Test func noNetworkShowsAsOffline() async {
        let store = list(nil)
        await store.model.refresh()
        #expect(store.state.content == .failed(.unreachable))
    }

    @Test func theChatStoreFollowsItsModel() async {
        var answer = ChatMessage(role: .assistant, text: "Hello", id: 2)
        answer.model = "m"
        let page = ChatPage(
            id: "c1", title: "One", messages: [ChatMessage(role: .user, text: "Hi", id: 1), answer])
        let store = ChatStore(ChatModel(source: FixedSource(page: page)))
        #expect(store.page.phase == .loading)
        await store.model.refresh()
        #expect(store.page.title == "One")
        #expect(store.page.turnRows.isEmpty)
        #expect(store.turn.map(\.id) == ["m1/user", "m2/answer"])
        #expect(store.changes == 1)
        await store.model.refresh()
        #expect(store.changes == 1)
        // The person scrolls up.
        #expect(!store.scrolled(to: .init(offset: 500, screen: 500, content: 1000)))
        #expect(!store.scrolled(to: .init(offset: 100, screen: 500, content: 1000)))
        #expect(!store.isAtEnd)
        #expect(!store.model.state.end.isAtEnd)
        store.showEnd()
        #expect(store.model.state.end.isAtEnd)
        store.model.stop()
    }
}
