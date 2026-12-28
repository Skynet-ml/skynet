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
        /// The search that gave `chats`, as the server got it.
        var answeredSearch = ""
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?

    static let firstPage = 30
    /// The page of a quiet read of a longer list.
    static let quietPage = 50
    /// The longest title that the server takes.
    static let longestTitle = 200
    /// The longest search that the server takes.
    nonisolated static let longestSearch = 200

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
    /// The reload that runs is the person's, and not a quiet one. It starts the list again.
    private var isRefresh = false
    /// The older chat whose mark the last quiet read checked, so that the next one goes on below it.
    private var checkedChatID: String?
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
        isRefresh = true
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
            self.pager.update([new])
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
            self.pager.remove(id)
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
        (isReadingMore, isRefresh) = (false, false)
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
                    ? try await readHead(query)
                    : try await read(query, from: pager) { [count = pager.chats.count] in $0.chats.count > count }
                guard epoch == self.epoch else { return }
                isReadingMore = false
                // A quiet reload is not the person's refresh, so it allows no new automatic page.
                if reloads, isRefresh { (state.olderFailed, isRefresh) = (false, false) }
                (pager, pagerQuery) = (next, query)
                (state.chats, state.answeredSearch) = (next.chats, query)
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
                (wantsReload, wantsMore, isReadingMore, isRefresh) = (false, false, false, false)
            }
        }
        guard epoch == self.epoch else { return }
        loadTask = nil
        state.isLoading = false
        poll()
    }

    /// The text as the server gets it. The server counts code points, not characters.
    nonisolated static func trimmed(_ text: String, to longest: Int) -> String {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return String(String.UnicodeScalarView(text.unicodeScalars.prefix(longest)))
    }

    /// Reads the start of the list, and at most one older page for a mark. So the cost of a quiet read does
    /// not grow with the chats that the person loaded.
    ///
    /// The person sees an older chat as it was, until it comes to the start: a message, a pin or a new
    /// name does that. A mark can end without it, so one older chat with a mark is checked each time. A chat
    /// that another device deleted stays until a refresh.
    private func readHead(_ search: String) async throws -> ChatPager {
        if isRefresh || search != pagerQuery || pager.chats.isEmpty {
            return try await read(search, from: ChatPager()) { !$0.chats.isEmpty }
        }
        var next = pager
        let size = pager.chats.count > Self.firstPage + 1 ? Self.quietPage : Self.firstPage
        // New chats come below the pinned ones.
        let head = try await read(search, from: ChatPager(), size: size) { head in
            head.chats.last.map { !search.isEmpty || !$0.isPinned } ?? false
        }
        if search.isEmpty {
            next.merge(head: head)
        } else {
            // The best match comes first, and the phone does not know the match. So the order stays.
            next.update(head.chats)
        }
        let marked = next.chats.indices.dropFirst(head.chats.count).filter { next.chats[$0].activity != .idle }
        // The next one below the chat of the last check, and then from the top again.
        let last = next.chats.firstIndex { $0.id == checkedChatID } ?? -1
        guard let index = marked.first(where: { $0 > last }) ?? marked.first else { return next }
        let id = next.chats[index].id
        let page = try await client.chats(
            search: search, limit: Self.quietPage, offset: max(0, index - Self.quietPage / 2)
        ).compactMap { $0 }
        checkedChatID = id
        next.update(page)
        if !page.contains(where: { $0.id == id }) { next.clearMark(id) }
        return next
    }

    private func read(
        _ search: String, from start: ChatPager, size: Int = firstPage, until isEnough: (ChatPager) -> Bool
    ) async throws -> ChatPager {
        var pager = start
        var restarts = 0
        while !pager.reachedEnd, !isEnough(pager) {
            // One row more than needed, because the first row repeats the one before the page.
            let limit = min(ChatHistoryClient.largestPage, size + 1)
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

    /// Puts a new start of the list above the older chats that are loaded.
    ///
    /// A chat that changes moves up, so a loaded chat can be anywhere in the new start. All chats that are
    /// newer than its last one are in it, and all pinned ones.
    mutating func merge(head: ChatPager) {
        let old = Dictionary(chats.map { ($0.id, $0.updatedAt) }, uniquingKeysWith: { first, _ in first })
        // Without one chat that did not change, more chats can be new than the start holds.
        guard !head.reachedEnd, let last = head.chats.last?.updatedAt,
            head.chats.contains(where: { chat in !chat.isPinned && old[chat.id].map { $0 == chat.updatedAt } ?? false })
        else {
            self = head
            return
        }
        // A chat that belongs into the start and is not there was deleted.
        var older = chats.filter { !head.seen.contains($0.id) && ($0.updatedAt ?? .distantPast) <= last }
        if older.contains(where: \.isPinned) {
            for index in older.indices { older[index].isPinned = false }
            older = older.enumerated().sorted { left, right in
                let times = (left.element.updatedAt ?? .distantPast, right.element.updatedAt ?? .distantPast)
                return times.0 == times.1 ? left.offset < right.offset : times.0 > times.1
            }.map(\.element)
        }
        chats = head.chats + older
        seen = Set(chats.map(\.id))
        nextOffset = chats.count
    }

    /// Takes the new state of loaded chats and keeps the order.
    mutating func update(_ new: [ChatSummary]) {
        let new = Dictionary(new.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        chats = chats.map { new[$0.id] ?? $0 }
    }

    mutating func clearMark(_ id: String) {
        if let index = chats.firstIndex(where: { $0.id == id }) { chats[index].activity = .idle }
    }

    mutating func remove(_ id: String) {
        guard seen.remove(id) != nil else { return }
        chats.removeAll { $0.id == id }
        nextOffset = max(0, nextOffset - 1)
    }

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
