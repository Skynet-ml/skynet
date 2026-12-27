import Foundation

/// Where the transcript of one chat comes from. The chat screen knows no more than this.
public protocol ChatSource: Sendable {
    /// The newest messages, or the ones before the message `before`; oldest first.
    func load(limit: Int, before: Int?) async throws -> ChatPage

    /// Join a turn that runs, from its first event or after the `place` of a frame.
    /// The end of the reader ends only the connection, not the turn.
    func follow(
        turnID: String, after place: String?, replayUntil: Int
    ) -> AsyncThrowingStream<ChatUpdate, any Error>
}

/// A chat of the Skynet account.
public struct CloudChatSource: ChatSource {
    private let id: String
    private let history: ChatHistoryClient
    private let client: ChatClient

    public init(conversationID: String, history: ChatHistoryClient, client: ChatClient) {
        id = conversationID
        self.history = history
        self.client = client
    }

    public func load(limit: Int, before: Int?) async throws -> ChatPage {
        try await history.page(id, limit: limit, before: before)
    }

    public func follow(
        turnID: String, after place: String?, replayUntil: Int
    ) -> AsyncThrowingStream<ChatUpdate, any Error> {
        client.follow(turnID: turnID, after: place, replayUntil: replayUntil)
    }
}

/// Stands in for the source of a new chat, which the server does not have yet.
struct NoChatSource: ChatSource {
    func load(limit: Int, before: Int?) async throws -> ChatPage { ChatPage(id: "") }
    func follow(
        turnID: String, after place: String?, replayUntil: Int
    ) -> AsyncThrowingStream<ChatUpdate, any Error> {
        AsyncThrowingStream { $0.finish() }
    }
}
