import Foundation

/// A rename or a delete that did not take effect.
public struct ChatListNotice: Sendable, Equatable {
    public enum Action: Sendable {
        case rename, delete
    }

    public let chatID: String
    public let action: Action
    public let failure: ChatFailure
}

/// The state and actions of the conversation list. It has no UI types: the view reads `state` and calls the
/// methods.
///
/// The view calls `start()` when the list or the app comes to the front, and `stop()` when it leaves.
@MainActor
public final class ChatListModel {
    public struct State: Sendable, Equatable {
        public internal(set) var phase = ChatPhase.loading
        /// Pinned chats first, then the newest first, as the server sorts them. A search sorts by its match.
        public internal(set) var chats: [ChatSummary] = []
        public internal(set) var search = ""
        public internal(set) var hasAllChats = false
        public internal(set) var isLoading = false
        public internal(set) var isOffline = false
        /// The phone has a network. `isOffline` also counts a server that does not answer.
        public internal(set) var hasNetwork = true
        /// Why the newest load failed; the rows are then older.
        public internal(set) var failure: ChatFailure?
        /// The chat whose delete waits for the person's confirmation.
        public internal(set) var deletePrompt: ChatSummary?
        /// The chats with a rename or a delete that is not finished.
        public internal(set) var busyChatIDs: Set<String> = []
        /// The oldest change that failed and that the person did not close yet.
        public var notice: ChatListNotice? { notices.first }
        /// The last older page failed. The list then asks for it only after a tap, a refresh or a network return.
        public internal(set) var olderFailed = false
        var notices: [ChatListNotice] = []
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?

    static let firstPage = 30
    /// The longest title that the server takes.
    static let longestTitle = 200
    /// The longest search that the server takes.
    static let longestSearch = 200

    private let client: ChatHistoryClient
    private let pace: ChatPace
    private var pager = ChatPager()
    /// The search that gave the rows of `pager`.
    private var pagerQuery = ""
    private var isStarted = false
    /// Work from an older epoch is out of date, and its answer is dropped.
    private var epoch = 0
    private var loadTask: Task<Void, Never>?
    private var pollTask: Task<Void, Never>?
    private var wantsReload = false
    private var wantsMore = false
    private var isReadingMore = false
    /// The reload that runs is the person's, and not a quiet one.
    private var allowsOlderPage = false
    /// The newest change of each chat. The next change of the same chat waits for it.
    private var changes: [String: Task<Void, Never>] = [:]

    public init(client: ChatHistoryClient, pace: ChatPace = .live) {
        self.client = client
        self.pace = pace
    }

    public func start() {
        guard !isStarted else { return }
        isStarted = true
        dropWork()
        requestReload()
    }

    public func stop() {
        isStarted = false
        dropWork()
    }

    public func networkChanged(isOnline: Bool) {
        if isOnline, !state.hasNetwork { state.olderFailed = false }
        if state.hasNetwork != isOnline { state.hasNetwork = isOnline }
        guard state.isOffline == isOnline else { return }
        state.isOffline = !isOnline
        if isOnline, isStarted {
            dropWork()
            requestReload()
        }
    }

    /// Pull to refresh. It returns when the list is new.
    public func refresh() async {
        dropWork()
        allowsOlderPage = true
        requestReload()
        await loadTask?.value
    }

    /// The server searches in the titles and in the messages.
    public func setSearch(_ text: String) {
        guard text != state.search else { return }
        dropWork()
        state.search = text
        state.olderFailed = false
        requestReload(after: ChatPace.typing)
    }

    /// Reads the next older page.
    ///
    /// - Parameter automatic: The list asks, and not the person. After a failure this does nothing, because
    ///   the row stays on the screen and nothing would tell the person that the list waits.
    public func loadMore(automatic: Bool = false) {
        guard !state.hasAllChats, state.phase == .ready, !(automatic && (state.olderFailed || isReadingMore))
        else { return }
        state.olderFailed = false
        wantsMore = true
        runLoads()
    }

    // MARK: Rename and delete

    public func rename(_ chat: ChatSummary, to title: String) async {
        let title = Self.trimmed(title, to: Self.longestTitle)
        guard !title.isEmpty, title != chat.title else { return }
        await change(chat.id, .rename) {
            let new = try await self.client.rename(chat.id, to: title)
            if let index = self.state.chats.firstIndex(where: { $0.id == new.id }) { self.state.chats[index] = new }
        }
    }

    public func askToDelete(_ chat: ChatSummary) {
        state.notices.removeAll { $0.chatID == chat.id }
        state.deletePrompt = chat
    }

    public func dismissPrompt() {
        state.deletePrompt = nil
    }

    public func dismissNotice() {
        if !state.notices.isEmpty { state.notices.removeFirst() }
    }

    /// - Parameter chat: The chat that the dialog showed. A closing dialog clears `deletePrompt` first.
    public func confirmDelete(_ chat: ChatSummary? = nil) async {
        guard let id = (chat ?? state.deletePrompt)?.id else { return }
        state.deletePrompt = nil
        await change(id, .delete) {
            do {
                try await self.client.delete(id)
            } catch ChatFailure.refused(404, _) {
                // Another device deleted it first.
            }
            self.state.chats.removeAll { $0.id == id }
        }
    }

    private func change(
        _ id: String, _ action: ChatListNotice.Action, _ work: @escaping @MainActor () async throws -> Void
    ) async {
        let earlier = changes[id]
        let change = Task {
            await earlier?.value
            await self.run(id, action, work)
        }
        changes[id] = change
        state.busyChatIDs.insert(id)
        await change.value
        guard changes[id] == change else { return }
        changes[id] = nil
        state.busyChatIDs.remove(id)
    }

    private func run(
        _ id: String, _ action: ChatListNotice.Action, _ work: @MainActor () async throws -> Void
    ) async {
        state.notices.removeAll { $0.chatID == id }
        dropWork()
        do {
            try await work()
        } catch {
            state.notices.append(ChatListNotice(chatID: id, action: action, failure: ChatFailure(error)))
        }
        // An answer from before the change can still show the old row, so it is dropped.
        dropWork()
        requestReload()
        await loadTask?.value
    }

    // MARK: Loading

    private func dropWork() {
        epoch += 1
        loadTask?.cancel()
        pollTask?.cancel()
        (loadTask, pollTask) = (nil, nil)
        // The row at the end of the list stays on the screen and does not ask again.
        (wantsReload, wantsMore) = (false, wantsMore || isReadingMore)
        (isReadingMore, allowsOlderPage) = (false, false)
        state.isLoading = false
    }

    private func requestReload(after seconds: Double = 0) {
        wantsReload = true
        runLoads(after: seconds)
    }

    private func runLoads(after seconds: Double = 0) {
        guard loadTask == nil else { return }
        let epoch = epoch
        state.isLoading = true
        loadTask = Task {
            if seconds > 0 {
                do { try await self.pace.sleep(seconds) } catch { return }
            }
            await self.loadAll(epoch)
        }
    }

    private func loadAll(_ epoch: Int) async {
        while epoch == self.epoch, wantsReload || wantsMore {
            let reloads = wantsReload
            let query = Self.trimmed(state.search, to: Self.longestSearch)
            if reloads { wantsReload = false } else { (wantsMore, isReadingMore) = (false, true) }
            do {
                let next =
                    reloads
                    ? try await read(query, from: ChatPager(), until: max(Self.firstPage, state.chats.count))
                    : try await read(query, from: pager, until: pager.chats.count + 1)
                guard epoch == self.epoch else { return }
                isReadingMore = false
                // A quiet reload is not the person's refresh, so it allows no new automatic page.
                if reloads, allowsOlderPage { (state.olderFailed, allowsOlderPage) = (false, false) }
                (pager, pagerQuery) = (next, query)
                state.chats = next.chats
                state.hasAllChats = next.reachedEnd
                state.phase = .ready
                state.isOffline = false
                state.failure = nil
            } catch {
                guard epoch == self.epoch else { return }
                let failure = ChatFailure(error)
                if failure == .unreachable { state.isOffline = true }
                state.failure = failure
                if query != pagerQuery {
                    // The rows of another search are no answer to this one.
                    (pager, pagerQuery) = (ChatPager(), query)
                    (state.chats, state.hasAllChats) = ([], false)
                }
                if state.chats.isEmpty { state.phase = .failed(failure) }
                if wantsMore || isReadingMore { state.olderFailed = true }
                (wantsReload, wantsMore, isReadingMore) = (false, false, false)
            }
        }
        guard epoch == self.epoch else { return }
        loadTask = nil
        state.isLoading = false
        poll()
    }

    /// The text as the server gets it. The server counts code points, not characters.
    private static func trimmed(_ text: String, to longest: Int) -> String {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return String(String.UnicodeScalarView(text.unicodeScalars.prefix(longest)))
    }

    private func read(_ search: String, from start: ChatPager, until count: Int) async throws -> ChatPager {
        var pager = start
        var restarts = 0
        while !pager.reachedEnd, pager.chats.count < count {
            // One row more than needed, because the first row repeats the one before the page.
            let limit = min(ChatHistoryClient.largestPage, max(Self.firstPage, count - pager.chats.count) + 1)
            let page = try await client.chats(search: search, limit: limit, offset: pager.requestOffset)
            // A list that changes on each read must still end, so the third restart takes what it gets.
            if !pager.append(page, limit: limit, checkOverlap: restarts < 3) {
                restarts += 1
                pager = ChatPager()
            }
        }
        return pager
    }

    /// No stream tells when a chat begins to work, so the marks come from a new read.
    private func poll() {
        guard isStarted, pollTask == nil else { return }
        let epoch = epoch
        pollTask = Task {
            do { try await self.pace.sleep(ChatPace.quiet) } catch { return }
            guard epoch == self.epoch else { return }
            self.pollTask = nil
            self.requestReload()
        }
    }
}

/// Puts offset pages together while the list changes on the server.
///
/// Each page begins with the last row of the page before it. When that row is another one, rows left the
/// list, and the pages would have a gap. A new row only moves the others down, and a repeat is dropped.
struct ChatPager {
    private(set) var chats: [ChatSummary] = []
    private(set) var reachedEnd = false
    private var nextOffset = 0
    private var seen: Set<String> = []

    var requestOffset: Int { max(0, nextOffset - 1) }

    /// False when the pages do not fit, and the list must be read again from its start.
    mutating func append(_ page: [ChatSummary?], limit: Int, checkOverlap: Bool) -> Bool {
        let offset = requestOffset
        if checkOverlap, nextOffset > 0 {
            guard let first = page.first else { return false }
            if let first, !seen.contains(first.id) { return false }
        }
        for chat in page.compactMap({ $0 }) where seen.insert(chat.id).inserted { chats.append(chat) }
        // The server gives no total. A short page is the last one.
        reachedEnd = page.count < limit || offset + page.count <= nextOffset
        nextOffset = max(nextOffset, offset + page.count)
        return true
    }
}
