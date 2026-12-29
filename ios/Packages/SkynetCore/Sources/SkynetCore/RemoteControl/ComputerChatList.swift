import Foundation

/// The chat list of a computer, from its snapshot, its further pages and its events.
public struct ComputerChatList: Sendable {
    public struct Chat: Decodable, Equatable, Identifiable, Sendable {
        /// `idle` is a chat with no turn yet. A state that this version does not know reads as `idle`.
        public enum State: String, Sendable { case idle, working, needsYou = "needs_you", done, failed }

        public let id: String
        public let title: String
        public let state: State
        let updatedAt: Int64

        private enum CodingKeys: String, CodingKey {
            case title, state
            case id = "chat_id"
            case updatedAt = "updated_at"
        }

        public init(from decoder: any Decoder) throws {
            let fields = try decoder.container(keyedBy: CodingKeys.self)
            id = try fields.decode(String.self, forKey: .id)
            title = try fields.decode(String.self, forKey: .title)
            state = State(rawValue: try fields.decode(String.self, forKey: .state)) ?? .idle
            updatedAt = try fields.decode(Int64.self, forKey: .updatedAt)
        }
    }

    private struct Page: Decodable {
        let chats: [Chat]
        let next_cursor: String?
    }

    private struct Event: Decodable {
        let chat: Chat?
        let chat_id: String?
    }

    private var byID: [String: Chat] = [:]
    /// Asks for the next page of the snapshot. Nil means that the list is complete.
    public private(set) var nextCursor: String?

    public init() {}

    /// Newest first.
    public var chats: [Chat] {
        byID.values.sorted { ($0.updatedAt, $0.id) > ($1.updatedAt, $1.id) }
    }

    /// Starts again with the first page.
    public mutating func load(_ snapshot: Data) throws {
        let page = try JSONDecoder().decode(Page.self, from: snapshot)
        self = ComputerChatList()
        add(page)
    }

    public mutating func add(page data: Data) throws {
        add(try JSONDecoder().decode(Page.self, from: data))
    }

    private mutating func add(_ page: Page) {
        nextCursor = page.next_cursor
        for chat in page.chats { byID[chat.id] = chat }
    }

    public mutating func apply(_ event: Data) throws {
        let event = try JSONDecoder().decode(Event.self, from: event)
        if let chat = event.chat {
            byID[chat.id] = chat
        } else if let id = event.chat_id {
            byID[id] = nil
        }
    }
}

extension ComputerRelay {
    /// Follows the chat list. Each value is the complete list at that time.
    public func chatLists() -> AsyncThrowingStream<[ComputerChatList.Chat], any Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    while try await !followList(continuation) {}
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error is DecodingError ? RelayFailure.badEvent : error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Returns false when the connection ended between two pages. The events after the snapshot do not
    /// have the missing pages, so the list must start again.
    private func followList(
        _ lists: AsyncThrowingStream<[ComputerChatList.Chat], any Error>.Continuation
    ) async throws -> Bool {
        var list = ComputerChatList()
        let updates = await follow(PairedRelaySession.chatsTopic) { lastEventID in
            try RemoteCommand(.chatsFollowList, body: ["after": lastEventID ?? "none"])
        }
        for try await update in updates {
            switch update {
            case .snapshot(let body, _):
                try list.load(body)
                while let cursor = list.nextCursor {
                    do {
                        try list.add(page: await send(RemoteCommand(.chatsList, body: ["cursor": cursor]), timeout: .seconds(60)))
                    } catch let failure as RelayFailure
                        where [.answerLost, .unreachable, .offline, .sessionEnded].contains(failure)
                    {
                        return false
                    }
                }
            case .event(_, let body):
                try list.apply(body)
            }
            lists.yield(list.chats)
        }
        return true
    }
}
