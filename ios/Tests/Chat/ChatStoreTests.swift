import Foundation
import SkynetCore
import SkynetUI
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

        func follow(
            turnID: String, after place: String?, replayUntil: Int
        ) -> AsyncThrowingStream<ChatUpdate, any Error> {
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

    @Test func anAnswerHasARowForEachMarkdownBlock() async {
        var answer = ChatMessage(role: .assistant, text: "# Plan\n\n- one\n- two\n\n```swift\nlet a = 1\n```", id: 2)
        answer.model = "m"
        let page = ChatPage(id: "c1", messages: [ChatMessage(role: .user, text: "Hi", id: 1), answer])
        let store = ChatStore(ChatModel(source: FixedSource(page: page)))
        await store.model.refresh()
        let blocks = store.turn.compactMap { if case .markdown(_, let part) = $0 { part.block } else { nil } }
        #expect(blocks == MarkdownDocument(answer.text).blocks)
        #expect(blocks.count == 4)
        #expect(store.turn.map(\.isContinuation) == [false, false, true, true, true])
        #expect(Set(store.turn.map(\.id)).count == 5)
        store.model.stop()
    }

    /// Gives one turn for each page, and says that older ones exist.
    private struct PagedSource: ChatSource {
        func load(limit: Int, before: Int?) async throws -> ChatPage {
            let first = (before ?? 101) - 2
            return ChatPage(
                id: "c1", title: "One",
                messages: [
                    ChatMessage(role: .user, text: "Hi", id: first),
                    ChatMessage(role: .assistant, text: "Hello", id: first + 1),
                ], hasMore: true)
        }

        func follow(
            turnID: String, after place: String?, replayUntil: Int
        ) -> AsyncThrowingStream<ChatUpdate, any Error> {
            AsyncThrowingStream { $0.finish() }
        }
    }

    @Test func olderMessagesKeepThePlaceOfTheFirstRow() async throws {
        let store = ChatStore(ChatModel(source: PagedSource()))
        await store.model.refresh()
        let first = try #require(store.placedIDs.first)
        store.listFrame = CGRect(x: 0, y: 100, width: 400, height: 600)
        store.placed(first, at: CGRect(x: 0, y: 160, width: 400, height: 100))
        await store.model.loadOlder()
        #expect(store.placedIDs.first != first)
        // 60 points below the top of the list, as before: 0.12 * 600 - 0.12 * 100.
        #expect(store.olderAnchor == ChatPlaceAnchor(id: first, y: 0.12))

        // With no known place the old first row goes to the top.
        store.placed(first, at: nil)
        let next = try #require(store.placedIDs.first)
        await store.model.loadOlder()
        #expect(store.olderAnchor == ChatPlaceAnchor(id: next, y: 0))
        store.model.stop()
    }
}
