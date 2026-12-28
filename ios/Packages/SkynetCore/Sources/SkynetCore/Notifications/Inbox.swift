import Foundation

public struct InboxSnapshot: Equatable, Sendable {
    public enum Status: Sendable {
        case loading, ready
        /// The first load failed. A later failure keeps the loaded items and `ready`.
        case failed
    }

    public var status: Status
    public var items: [NotificationItem]
    /// Nil until the server gives the first count.
    public var unread: Int?
    public var hasMore: Bool
    public var loadingMore: Bool
    public var clearing: Bool

    /// The state before the first answer.
    public static let initial = InboxSnapshot(
        status: .loading, items: [], unread: nil, hasMore: false, loadingMore: false, clearing: false)

    /// What the screen shows.
    public enum Content: Sendable {
        case loading, failed, empty, items
    }

    public var content: Content {
        switch status {
        case .loading: .loading
        case .failed: .failed
        case .ready: items.isEmpty ? .empty : .items
        }
    }

    public var canClear: Bool { !items.isEmpty && !clearing }
}

/// The inbox of one account. Make a new one for each sign-in and `close` it at sign-out,
/// so a late answer cannot reach another account.
///
/// `items` and `serverUnread` hold what the server said. `reading` holds the reads that wait
/// for an answer, and the snapshot adds them. So a refused read needs no undo.
public actor Inbox {
    /// For one reader. It gives the newest snapshot.
    public nonisolated let updates: AsyncStream<InboxSnapshot>

    private let client: NotificationClient
    private let system: any NotificationSystem
    private let publisher: AsyncStream<InboxSnapshot>.Continuation
    private var calls = SerialCalls()

    private var status = InboxSnapshot.Status.loading
    private var items: [NotificationItem] = []
    private var cursor: String?
    private var serverUnread: Int?
    private var reading: [String: Date] = [:]
    private var loadingMore = false
    private var olderFailed = false
    private var clearing = false
    private var closed = false

    public init(
        account: SessionAccount, transport: any NotificationTransport, system: any NotificationSystem
    ) {
        client = NotificationClient(transport: transport, account: account)
        self.system = system
        (updates, publisher) = AsyncStream.makeStream(bufferingPolicy: .bufferingNewest(1))
    }

    public var snapshot: InboxSnapshot {
        let read = items.filter { $0.isUnread && reading[$0.id] != nil }.count
        return InboxSnapshot(
            status: status,
            items: items.map { item in
                var item = item
                item.readAt = item.readAt ?? reading[item.id]
                return item
            },
            unread: serverUnread.map { max(0, $0 - read) },
            hasMore: cursor != nil,
            loadingMore: loadingMore,
            clearing: clearing)
    }

    /// Reads the newest page and the unread count. Call it when the tab opens, when the app
    /// comes to the front and when a push arrives. It shows no load after a failure: a view that
    /// refreshes when its state changes would then refresh without an end.
    public func refresh() async {
        _ = await calls.add { await self.readHead() }.result
    }

    /// The person asks for the list again after a failure.
    public func retry() async {
        if status == .failed {
            status = .loading
            publish()
        }
        await refresh()
    }

    /// Reads the next older page.
    ///
    /// - Parameter automatic: The list asks, and not the person. After a failure this does nothing until
    ///   a tap or a refresh works. Without a network the list would ask again and again.
    public func loadMore(automatic: Bool = false) async {
        guard cursor != nil, !loadingMore, !(automatic && olderFailed) else { return }
        loadingMore = true
        publish()
        _ = await calls.add { await self.readOlder() }.result
    }

    /// Marks the item as read and returns the screen to open.
    public func open(_ item: NotificationItem) async -> PushTarget {
        await markRead(item.id)
        return item.target
    }

    /// Call when a chat or run opens in any way, and when a push arrives for the one on the
    /// screen. The payload has no notification id, so the target finds the items.
    public func opened(_ target: PushTarget) async {
        guard target != .inbox else { return }
        await refresh()
        for item in items where item.target == target {
            await markRead(item.id)
        }
    }

    /// Removes the items that the person sees and, when the list has more pages, all older ones.
    /// Each other item arrived later and stays.
    public func clear() async throws {
        guard let oldest = items.last, !clearing else { return }
        let shown = Clear(ids: Set(items.map(\.id)), olderThan: cursor == nil ? nil : oldest)
        clearing = true
        publish()
        try await calls.add { try await self.removeAll(shown) }.value
    }

    /// Stops all changes to the snapshot and the badge.
    public func close() {
        closed = true
        publisher.finish()
    }

    private func publish() {
        guard !closed else { return }
        let snapshot = snapshot
        publisher.yield(snapshot)
        // Always, also for an equal count: a push can change the badge without the app.
        if let unread = snapshot.unread { system.setBadge(unread) }
    }

    private func readHead(replacing: Bool = false) async {
        guard !closed else { return }
        do {
            let page = try await client.page(cursor: nil)
            let unread = try await client.unreadCount()
            merge(page, replacing: replacing)
            serverUnread = unread
            status = .ready
            olderFailed = false
        } catch {
            if status != .ready { status = .failed }
        }
        publish()
    }

    /// Puts the new head above the older items that are already loaded. Without a common item
    /// there can be a gap between them, so the list starts again from the head.
    private func merge(_ head: NotificationPage, replacing: Bool) {
        let ids = Set(head.items.map(\.id))
        if !replacing, head.nextCursor != nil, let last = items.lastIndex(where: { ids.contains($0.id) }),
            last + 1 < items.count
        {
            items = head.items + items[(last + 1)...]
        } else {
            items = head.items
            cursor = head.nextCursor
        }
    }

    private func readOlder() async {
        defer {
            loadingMore = false
            publish()
        }
        // A refresh or a clear before this call can have removed the older pages.
        guard !closed, let cursor else { return }
        guard let page = try? await client.page(cursor: cursor) else {
            olderFailed = true
            return
        }
        olderFailed = false
        let ids = Set(items.map(\.id))
        items += page.items.filter { !ids.contains($0.id) }
        self.cursor = page.nextCursor
    }

    private func markRead(_ id: String) async {
        guard reading[id] == nil, items.contains(where: { $0.id == id && $0.isUnread }) else { return }
        reading[id] = Date()
        publish()
        _ = await calls.add { await self.sendRead(id) }.result
    }

    private func sendRead(_ id: String) async {
        guard !closed else { return }
        do {
            try await client.markRead(id)
            if let index = items.firstIndex(where: { $0.id == id && $0.isUnread }) {
                items[index].readAt = reading[id]
                serverUnread = serverUnread.map { max(0, $0 - 1) }
            }
        } catch NotificationTransportError.status(404) {
            items.removeAll { $0.id == id }
            await readHead()
        } catch {}
        reading[id] = nil
        publish()
    }

    private func removeAll(_ shown: Clear) async throws {
        guard !closed else { return }
        do {
            try await sendRemoval(shown)
        } catch {
            clearing = false
            // Some items can be gone on the server.
            await readHead(replacing: true)
            throw error
        }
        clearing = false
        items = []
        cursor = nil
        serverUnread = 0
        await readHead(replacing: true)
    }

    /// The clear route takes every item that exists when it arrives. So it is used only when
    /// the server has no item that must stay.
    private func sendRemoval(_ clear: Clear) async throws {
        var keepsOne = false
        var covered: [String] = []
        var next: String?
        repeat {
            let page = try await client.page(cursor: next)
            for item in page.items {
                if clear.covers(item) {
                    covered.append(item.id)
                } else {
                    keepsOne = true
                }
            }
            next = page.nextCursor
            // Only older items come after this one, and the clear route takes them too.
            if !keepsOne, let last = page.items.last, clear.isOlder(last) { break }
        } while next != nil
        if !keepsOne {
            if !covered.isEmpty { try await client.clear() }
            return
        }
        for id in covered {
            do {
                try await client.remove(id)
            } catch NotificationTransportError.status(404) {}
        }
    }
}

/// What one clear covers. The place in the list is not enough: product news arrives with the
/// date of its file, so a new item can be below items that the person saw.
private struct Clear: Sendable {
    let ids: Set<String>
    /// The last loaded item. Nil when the list had no more pages.
    let olderThan: NotificationItem?

    func covers(_ item: NotificationItem) -> Bool {
        ids.contains(item.id) || isOlder(item)
    }

    /// Uses the order of the server: the time, then the id.
    func isOlder(_ item: NotificationItem) -> Bool {
        guard let olderThan else { return false }
        return (item.createdAt, item.id) < (olderThan.createdAt, olderThan.id)
    }
}
