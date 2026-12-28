import Foundation

/// Whether the feed follows its end. It does so only while the person is at the end.
public struct ChatEndFollow: Sendable, Equatable {
    public private(set) var isAtEnd = true
    /// Something new came at the end while the person reads older text. The view shows "New messages".
    public private(set) var hasNewMessages = false

    mutating func move(isAtEnd: Bool) {
        self.isAtEnd = isAtEnd
        if isAtEnd { hasNewMessages = false }
    }

    mutating func note(_ old: [ChatRow], _ new: [ChatRow]) {
        guard !isAtEnd, !hasNewMessages else { return }
        let sizes = Dictionary(old.map { ($0.id, Self.size($0)) }, uniquingKeysWith: max)
        hasNewMessages = new.contains { Self.size($0) > sizes[$0.id, default: 0] }
    }

    private static func size(_ row: ChatRow) -> Int {
        switch row.content {
        case let .answer(text): text.utf8.count
        case let .work(work): work.items.count
        // It has nothing to read.
        case .working: 0
        default: 1
        }
    }
}

/// The state and actions of one chat's page. It has no UI types: the view reads `state` and calls the methods.
///
/// The view calls `start()` when the page or the app comes to the front, and `stop()` when the page closes or
/// the app goes to the background. The page keeps its content between the two.
@MainActor
public final class ChatModel {
    public enum Connection: Sendable, Equatable {
        /// No turn runs, or nobody can follow the one that runs.
        case idle
        case live, reconnecting
    }

    public struct State: Sendable, Equatable {
        public internal(set) var phase = ChatPhase.loading
        public internal(set) var title = ""
        /// The rows before the newest turn. They change only with a load.
        public internal(set) var earlierRows: [ChatRow] = []
        /// The rows of the newest turn, after `earlierRows`. They change with each event.
        public internal(set) var turnRows: [ChatRow] = []
        public internal(set) var isWorking = false
        public internal(set) var connection = Connection.idle
        public internal(set) var isOffline = false
        /// The phone has a network. `isOffline` also counts a server that does not answer.
        public internal(set) var hasNetwork = true
        /// Why the newest load failed; the content is then older.
        public internal(set) var failure: ChatFailure?
        public internal(set) var hasOlder = false
        public internal(set) var isLoadingOlder = false
        public internal(set) var olderFailure: ChatFailure?
        /// The row that was the first one before the newest load of older messages. It changes together with
        /// the rows. A list that holds this row at its place does not jump.
        public internal(set) var olderAnchor: String?
        public internal(set) var end = ChatEndFollow()
        /// Nil for a new chat until the server stored its first message.
        public internal(set) var conversationID: String?
        /// The turn that runs, as far as this phone knows. A lost turn still counts.
        public internal(set) var turnID: String?
        /// What the running turn asks the person now.
        public internal(set) var approvals: [ChatApproval] = []
        /// What the agent asked at the end of the newest turn. The next message is the answer.
        public internal(set) var question: ChatAskedQuestions?

        public var rows: [ChatRow] { earlierRows + turnRows }

        /// For a view that follows the rows on their own, because they change much more often.
        public var withoutRows: State {
            var state = self
            (state.earlierRows, state.turnRows) = ([], [])
            return state
        }
    }

    public private(set) var state = State() {
        didSet {
            onChange?(state)
            onState?()
        }
    }
    public var onChange: ((State) -> Void)?
    /// For the composer of the same chat: each event before its state, and each state.
    var onEvent: ((ChatFrame) -> Void)?
    var onState: (() -> Void)?

    static let pageSize = 40

    private var source: any ChatSource
    /// Opens the source of a new chat, when the server gave the chat an id.
    private let open: ((String) -> any ChatSource)?
    private let pace: ChatPace
    private var isStarted = false
    /// Work from an older epoch is out of date, and its answer is dropped.
    private var epoch = 0
    private var loadTask: Task<Void, Never>?
    private var wantsLoad = false
    private var followTask: Task<Void, Never>?
    private var pollTask: Task<Void, Never>?
    private var checkTask: Task<Void, Never>?

    /// The pages before the newest one.
    private var older: [ChatMessage] = []
    /// The newest page, and the turn that runs after it.
    private var chat = ChatTranscript()
    private var keys = ChatKeys()
    private var version: String?
    /// The messages from this one on can still get parts between them. When the server names no such message any
    /// more, or a later one, the ones that are here must be read again.
    private var openFrom: Int?

    /// The turn that `chat` shows live.
    private var turnID: String?
    /// The last event of the turn that `chat` holds.
    private(set) var place: String?
    /// The events of the turn up to this number are older than the join here.
    private(set) var replayUntil = 0
    /// The chat before the turn's first event.
    private var beforeTurn = ChatTranscript()
    private var turnStart = Date.distantPast
    private var unknown: [ChatUnknownEvent] = []
    private let memo = ChatWorkMemo()
    private var turnJustEnded = false
    /// A turn that runs, but whose events the server does not have.
    private var unseenTurn: String?
    /// The turn that the person stopped here. The server can name it for a short time after the stop.
    private var stoppedTurn: (id: String, isChecked: Bool)?
    /// The turn that this chat joined one more time after 410. It does that again only when a new event came in the
    /// meantime, so that no refusal gives a loop.
    private var rejoinedTurn: String?
    /// The next event is the turn's first one again. Until it comes, the text so far stays.
    private var startsAgain = false
    /// The error of the turn that this message started. The stored chat does not hold it.
    private var failure: (userID: Int?, ending: ChatEnding)?

    public init(source: any ChatSource, pace: ChatPace = .live) {
        self.source = source
        self.pace = pace
        open = nil
    }

    /// A chat that the server does not have yet. Its first `send` makes it.
    public init(newChat open: @escaping (_ conversationID: String) -> any ChatSource, pace: ChatPace = .live) {
        source = NoChatSource()
        self.open = open
        self.pace = pace
        state.phase = .ready
    }

    /// Shows a chat that another source reads, for example one on a computer. The model loads nothing itself.
    public init(mirror chat: ChatTranscript) {
        source = NoChatSource()
        open = nil
        pace = .live
        state.phase = .ready
        mirror(chat)
    }

    /// Shows the next state of a mirrored chat, with the turn that runs.
    public func mirror(_ chat: ChatTranscript, turnID: String? = nil, startedAt: Date = .now) {
        self.chat = chat
        self.turnID = turnID
        turnStart = startedAt
        showAll()
    }

    private var isStored: Bool { !(source is NoChatSource) }

    // MARK: Actions

    public func start() {
        guard !isStarted else { return }
        isStarted = true
        resume()
    }

    public func stop() {
        isStarted = false
        dropWork()
    }

    public func networkChanged(isOnline: Bool) {
        if state.hasNetwork != isOnline { state.hasNetwork = isOnline }
        guard state.isOffline == isOnline else { return }
        state.isOffline = !isOnline
        if isOnline, isStarted {
            dropWork()
            resume()
        }
    }

    /// Pull to refresh, and the retry of a failed first load. A turn that is live here goes on.
    public func refresh() async {
        dropWork()
        requestLoad()
        await loadTask?.value
    }

    /// The view calls this when the feed's first row comes near.
    public func loadOlder() async {
        guard state.hasOlder, !state.isLoadingOlder, let before = oldestID else { return }
        let epoch = epoch
        state.isLoadingOlder = true
        state.olderFailure = nil
        do {
            let page = try await source.load(limit: Self.pageSize, before: before)
            guard epoch == self.epoch else { return }
            // A new load of the newest page can have dropped the older ones.
            if before == oldestID { prepend(page) }
        } catch {
            guard epoch == self.epoch else { return }
            // An earlier message was written again on another device, so the first one here is gone.
            if ChatFailure(error).isPageGone { return await refresh() }
            state.olderFailure = ChatFailure(error)
        }
        state.isLoadingOlder = false
    }

    /// The view tells whether the feed's end is on the screen.
    public func setAtEnd(_ isAtEnd: Bool) {
        if state.end.isAtEnd != isAtEnd { state.end.move(isAtEnd: isAtEnd) }
    }

    // MARK: Sending

    /// See `ChatPage.ownKeyModel`.
    private(set) var ownKeyModel: String?

    /// The model of the newest turn; nil until the turn has an answer with one.
    var newestTurnModel: String? {
        chat.messages.reversed().prefix { !$0.startsTurn }.first { $0.model != nil }?.model
    }

    /// The newest stored message on the screen.
    var newestMessageID: Int? { chat.messages.compactMap(\.id).max() }

    /// Whether the chat holds a message with this text and these files that came after the message `id`.
    func hasMessage(_ text: String, media: [String], after id: Int?) -> Bool {
        (older + chat.messages).contains {
            $0.startsTurn && ($0.id ?? 0) > (id ?? 0) && $0.text == text
                && Set($0.media.compactMap(\.id)) == Set(media)
        }
    }

    /// The message that began the newest turn.
    var newestTurnMessage: ChatMessage? { chat.messages.last(where: \.startsTurn) }

    /// What went into the newest turn while it ran.
    var newestTurnSteers: [String] {
        chat.messages.reversed().prefix { !$0.startsTurn }.filter(\.isSteer).map(\.text)
    }

    /// Show and follow the turn that `updates` starts, and give its id. Until the server accepts it, nothing
    /// changes here and a failure throws. When the server has the message already, the chat loads and shows it.
    /// With `replacesLast`, the turn takes the place of the newest one.
    func send(
        _ message: ChatMessage, replacesLast: Bool = false, _ updates: AsyncThrowingStream<ChatUpdate, any Error>
    ) async throws -> String {
        try await withCheckedThrowingContinuation { answer in
            let send = SendTask()
            send.replacesLast = replacesLast
            send.task = Task { await self.readSend(message, updates, answer, send) }
        }
    }

    /// The task needs itself: it becomes the follower of the turn that it starts.
    private final class SendTask {
        var task: Task<Void, Never>?
        var replacesLast = false
    }

    private func readSend(
        _ message: ChatMessage, _ updates: AsyncThrowingStream<ChatUpdate, any Error>,
        _ answer: CheckedContinuation<String, any Error>, _ send: SendTask
    ) async {
        var started: (id: String, epoch: Int)?
        do {
            for try await update in updates {
                if let started {
                    guard await take(update, started.id, started.epoch) else { return }
                    continue
                }
                switch update {
                // The server ended the turn before its first event. `.gone` comes next.
                case let .frame(frame) where frame.event == .turnEnd:
                    break
                case let .frame(frame):
                    if case let .failure(code, _, _) = frame.event {
                        throw ChatFailure.refused(status: 200, code: code)
                    }
                    let id = begin(message, frame, replacesLast: send.replacesLast)
                    if let id { started = (id, epoch) }
                    guard let id else {
                        // The chat follows this turn already.
                        answer.resume(returning: turnID!)
                        return
                    }
                    answer.resume(returning: id)
                    followTask = send.task
                    guard await take(update, id, epoch) else { return }
                    guard isStarted else {
                        // The app went to the background. `start()` goes on after this event.
                        dropWork()
                        return
                    }
                case let .alreadySent(sent):
                    open(sent, message, replacesLast: send.replacesLast)
                    answer.resume(returning: sent.turnID)
                    return
                // The same send again tells more.
                case .gone, .lost:
                    throw ChatFailure.unreachable
                case .reconnecting, .restarted:
                    break
                }
            }
            guard let started else { throw ChatFailure.unreachable }
            endFollow(started.id, started.epoch)
        } catch {
            if let started {
                loseTurn(error, started.id, started.epoch)
            } else {
                answer.resume(throwing: ChatFailure(error))
            }
        }
    }

    /// Put the accepted message and its turn at the end of the chat. Nil when the chat follows this turn already.
    private func begin(_ message: ChatMessage, _ first: ChatFrame, replacesLast: Bool) -> String? {
        var message = message
        // The server names no turn in a chat of another person.
        var id = "sent-\(UUID().uuidString)"
        if case let .conversationMeta(conversationID, _, turn, messageID) = first.event {
            message.id = messageID
            id = turn ?? id
            if !isStored, let open { source = open(conversationID) }
        }
        if id == turnID, chat.state == .streaming, place != nil { return nil }
        dropWork()
        message.createdAt = pace.now()
        (failure, unseenTurn, stoppedTurn, turnJustEnded) = (nil, nil, nil, false)
        let isShown = message.id != nil && chat.messages.contains { $0.id == message.id }
        var messages = chat.messages
        if replacesLast, !isShown, let last = messages.lastIndex(where: \.startsTurn) {
            messages.removeSubrange(last...)
        }
        chat = ChatTranscript(
            conversationID: chat.conversationID, title: chat.title,
            messages: isShown ? messages : messages + [message])
        state.phase = .ready
        beginTurn(id, userID: message.id)
        showAll()
        return id
    }

    /// The server has the message already, and nobody can follow its turn. The stored chat has the rest. The message
    /// shows at once, because the load can fail: a question that it answers must not ask again.
    private func open(_ sent: ChatSentTurn, _ message: ChatMessage, replacesLast: Bool) {
        dropWork()
        if !isStored, let open { source = open(sent.conversationID) }
        (failure, turnID) = (nil, nil)
        var message = message
        // A turn has the id of its message.
        message.id = Int(sent.turnID)
        message.createdAt = pace.now()
        if message.id == nil || !chat.messages.contains(where: { $0.id == message.id }) {
            var messages = chat.messages
            if replacesLast, let last = messages.lastIndex(where: \.startsTurn) { messages.removeSubrange(last...) }
            chat = ChatTranscript(
                conversationID: sent.conversationID, title: chat.title, messages: messages + [message])
            if sent.isFinished {
                // Its answer is on the server, so "Try again" loads the chat and does not send.
                chat.startTurn()
                chat.loseConnection()
            }
        }
        if !sent.isFinished { unseenTurn = sent.turnID }
        showAll()
        requestLoad()
    }

    /// The server took the stop of the turn. The answer comes before the end of the turn, and a stop can still fail
    /// on the server. So the screen does not wait for the turn's last event, and the stored chat has the last word.
    func turnWasStopped(_ id: String) {
        guard state.turnID == id else { return }
        chat.stop()
        if unseenTurn == id { unseenTurn = nil }
        stoppedTurn = (id, false)
        // A load from before the stop still names the turn.
        dropWork()
        endFollow()
    }

    // MARK: Loading

    private var oldestID: Int? { (older.first { $0.id != nil } ?? chat.messages.first { $0.id != nil })?.id }

    private func dropWork() {
        epoch += 1
        for task in [loadTask, followTask, pollTask, checkTask] { task?.cancel() }
        (loadTask, followTask, pollTask, checkTask) = (nil, nil, nil, nil)
        wantsLoad = false
        state.isLoadingOlder = false
        state.connection = .idle
    }

    /// A turn that was live goes on after its last event. The stored chat has nothing newer until it ends.
    private func resume() {
        if chat.state == .streaming, place != nil, turnID != unseenTurn { follow() } else { requestLoad() }
    }

    private func requestLoad() {
        guard isStored else { return }
        wantsLoad = true
        guard loadTask == nil else { return }
        let epoch = epoch
        loadTask = Task { await self.loadNewest(epoch) }
    }

    private func loadNewest(_ epoch: Int) async {
        // A dropped load can begin after a newer one was asked for. It must not take the wish of that one.
        while epoch == self.epoch, wantsLoad {
            wantsLoad = false
            do {
                let page = try await newestPage()
                guard epoch == self.epoch else { return }
                state.isOffline = false
                state.failure = nil
                adopt(page)
            } catch {
                guard epoch == self.epoch else { return }
                let failure = ChatFailure(error)
                if failure.isNotFound {
                    showNotFound()
                    return
                }
                if failure == .unreachable { state.isOffline = true }
                state.failure = failure
                if state.phase != .ready { state.phase = .failed(failure) }
                wantsLoad = false
            }
        }
        guard epoch == self.epoch else { return }
        loadTask = nil
        poll()
    }

    /// The newest page, with the message that began the running turn: the turn's events begin after it. It also has
    /// all the messages here that changed for the last time.
    private func newestPage() async throws -> ChatPage {
        var page = try await source.load(limit: Self.pageSize, before: nil)
        while page.hasMore, let first = page.messages.first(where: { $0.id != nil })?.id,
            (page.turnID != nil && !page.messages.contains(where: \.startsTurn)) || missesEnd(page, from: first)
        {
            let earlier = try await source.load(limit: Self.pageSize, before: first)
            page.messages = earlier.messages + page.messages
            page.hasMore = earlier.hasMore && !earlier.messages.isEmpty
        }
        return page
    }

    /// Whether the messages that could change here can have their last form now.
    private func ends(_ page: ChatPage) -> Bool {
        guard let openFrom else { return false }
        return page.openFrom.map { $0 > openFrom } ?? true
    }

    /// Whether messages that are here, and that changed for the last time, come before the page.
    private func missesEnd(_ page: ChatPage, from first: Int) -> Bool {
        guard ends(page), let openFrom, !page.messages.contains(where: { $0.id.map { $0 <= openFrom } ?? false })
        else { return false }
        // With no such message here, the page can begin with a new part.
        return (older + chat.messages).first { $0.id != nil }?.id != first
    }

    private func showNotFound() {
        dropWork()
        (older, chat, turnID) = ([], ChatTranscript(), nil)
        state = State()
        state.phase = .notFound
    }

    private func rename(_ title: String) {
        chat.rename(title)
        beforeTurn.rename(title)
        state.title = title
    }

    private func adopt(_ page: ChatPage) {
        let justEnded = turnJustEnded
        turnJustEnded = false
        version = page.version
        ownKeyModel = page.ownKeyModel
        if let stopped = stoppedTurn {
            if page.turnID == stopped.id, !stopped.isChecked {
                // The server still ends it. When it runs at the next look too, the chat shows it again.
                stoppedTurn = (stopped.id, true)
                state.phase = .ready
                return
            }
            stoppedTurn = nil
        }
        if let runs = page.turnID, runs == turnID, chat.state == .streaming, place != nil || startsAgain {
            // The live turn is newer than the stored chat, which gets the reply only at its end.
            if followTask == nil, runs != unseenTurn { follow() }
            rename(page.title)
            // Earlier messages wait for the end of the turn.
            openFrom = openFrom ?? page.openFrom
            return
        }
        let userID = page.messages.last(where: \.startsTurn)?.id
        // The server can still name a turn that said here that it ended.
        let hasEnded = chat.state == .done || chat.state == .error
        let runs = page.turnID.flatMap { $0 == turnID && hasEnded ? nil : $0 }
        let endsEarlier = ends(page) && openFrom != userID
        openFrom = page.openFrom
        if justEnded, hasEnded, runs == nil, userID != nil, userID == chat.messages.last(where: \.startsTurn)?.id,
            !endsEarlier, holdsTurns(of: page)
        {
            // The turn is whole on the screen. A second copy of it would only move the feed.
            rename(page.title)
            state.phase = .ready
            return
        }
        keepOlder(than: page)
        if let failure, failure.userID != userID || runs != nil { self.failure = nil }
        chat = ChatTranscript(conversationID: page.id, title: page.title, messages: page.messages)
        (turnID, place, unknown, startsAgain) = (nil, nil, [], false)
        state.phase = .ready
        if let runs, runs != unseenTurn {
            unseenTurn = nil
            beginTurn(runs)
            follow()
        } else {
            unseenTurn = runs
            turnStart = began(page.messages.last(where: \.startsTurn))
        }
        showAll()
    }

    /// A message whose reply got lost can be stored before the turn that was live here.
    private func holdsTurns(of page: ChatPage) -> Bool {
        let held = Set((older + chat.messages).compactMap(\.id))
        return page.messages.allSatisfy { !$0.startsTurn || $0.id.map(held.contains) ?? true }
    }

    /// Keep the older pages when the new page goes on from them. After a gap, they load again.
    private func keepOlder(than page: ChatPage) {
        let held = older + chat.messages
        keys.adopt(page.messages, held: held)
        let first = page.messages.first { $0.id != nil }?.id
        older = first.flatMap { id in held.firstIndex { $0.id == id } }.map { Array(held[..<$0]) } ?? []
        if older.isEmpty { state.hasOlder = page.hasMore }
        state.olderAnchor = nil
    }

    private func prepend(_ page: ChatPage) {
        let held = Set((older + chat.messages).compactMap(\.id))
        let new = page.messages.filter { $0.id.map { !held.contains($0) } ?? true }
        // A page with nothing new would ask for itself again.
        guard !new.isEmpty else {
            state.hasOlder = false
            return
        }
        let anchor = state.rows.first?.id
        older = new + older
        if let from = page.openFrom { openFrom = min(openFrom ?? from, from) }
        var next = state
        next.hasOlder = page.hasMore
        next.olderAnchor = anchor
        (next.earlierRows, next.turnRows) = allRows()
        state = next
    }

    // MARK: Live turn

    private func began(_ message: ChatMessage?) -> Date {
        // The server's clock can be ahead of the phone's.
        min(message?.createdAt ?? pace.now(), pace.now())
    }

    /// Put the turn after the message that began it. Its events give all that comes after that message,
    /// also what the stored chat has already.
    private func beginTurn(_ id: String, userID: Int? = nil) {
        let start = chat.messages.lastIndex { $0.startsTurn && (userID == nil || $0.id == userID) }
        beforeTurn = ChatTranscript(
            conversationID: chat.conversationID, title: chat.title,
            messages: Array(chat.messages[..<(start.map { $0 + 1 } ?? 0)]))
        turnStart = began(beforeTurn.messages.last)
        turnID = id
        restartTurn()
    }

    private func restartTurn() {
        chat = beforeTurn
        chat.startTurn()
        (place, replayUntil, unknown, startsAgain) = (nil, 0, [], false)
    }

    private func follow() {
        // In the background nobody follows. `start()` goes on.
        guard let turnID, isStarted else { return }
        let epoch = epoch
        state.connection = place == nil ? .live : .reconnecting
        followTask = Task { await self.readTurn(turnID, epoch) }
    }

    private func readTurn(_ id: String, _ epoch: Int) async {
        do {
            for try await update in source.follow(turnID: id, after: place, replayUntil: replayUntil) {
                guard await take(update, id, epoch) else { return }
            }
        } catch {
            loseTurn(error, id, epoch)
            return
        }
        endFollow(id, epoch)
    }

    /// Whether the reader of the turn goes on. A stream can still give what it held when its reader was cancelled.
    private func isCurrent(_ id: String, _ epoch: Int) -> Bool {
        !Task.isCancelled && epoch == self.epoch && turnID == id
    }

    private func take(_ update: ChatUpdate, _ id: String, _ epoch: Int) async -> Bool {
        guard isCurrent(id, epoch) else { return false }
        switch update {
        case let .frame(frame):
            apply(frame)
        case let .reconnecting(attempt):
            state.connection = .reconnecting
            // The turn can end while its events do not come through, for example behind a proxy that holds them back.
            // The client tries for minutes then, and the stored chat tells at once.
            if attempt > 1 { checkTurn(id) }
        case .restarted:
            return await reloadTurn(id, epoch)
        // Only a send can be there already.
        case .gone, .alreadySent:
            if place != nil, rejoinedTurn != id {
                (rejoinedTurn, startsAgain, place, replayUntil) = (id, true, nil, 0)
            } else {
                unseenTurn = id
            }
        case .lost:
            chat.loseConnection()
        }
        return true
    }

    private func loseTurn(_ error: any Error, _ id: String, _ epoch: Int) {
        guard isCurrent(id, epoch) else { return }
        // A turn that the server refuses is as unknown as one with no log. Only the stored chat can tell.
        if ChatFailure(error) == .unreachable { chat.loseConnection() } else { unseenTurn = id }
        endFollow()
    }

    private func endFollow(_ id: String, _ epoch: Int) {
        if isCurrent(id, epoch) { endFollow() }
    }

    private func apply(_ frame: ChatFrame) {
        if state.connection != .live { state.connection = .live }
        if state.isOffline { state.isOffline = false }
        if startsAgain { restartTurn() }
        if !frame.isReplay, frame.place != nil { rejoinedTurn = nil }
        if case let .conversationMeta(_, _, _, userID?) = frame.event,
            chat.messages.last(where: \.startsTurn)?.id != userID, chat.messages.contains(where: { $0.id == userID }),
            let turnID
        {
            // A newer message is stored already, but this turn answers an earlier one.
            beginTurn(turnID, userID: userID)
        }
        (place, replayUntil) = (frame.place ?? place, frame.replayUntil)
        if case let .unknown(name, _) = frame.event, chat.state == .streaming, let last = chat.messages.last {
            if !unknown.contains(where: { $0.name == name }) {
                unknown.append(.init(name: name, message: chat.messages.count - 1, afterTools: last.tools.count))
            }
        }
        chat.apply(frame.event)
        onEvent?(frame)
        switch frame.event {
        // These can change an earlier turn.
        case .conversationMeta, .backgroundEnd, .subagentWaiting, .compaction: showAll()
        default: showTurn()
        }
    }

    /// The server has a new log of the turn, so its events come again from the first one.
    private func reloadTurn(_ id: String, _ epoch: Int) async -> Bool {
        let page = try? await newestPage()
        guard !Task.isCancelled, epoch == self.epoch, turnID == id else { return false }
        if let page {
            guard page.turnID == id else {
                endFollow()
                return false
            }
            keepOlder(than: page)
            (version, openFrom) = (page.version, page.openFrom)
            chat = ChatTranscript(conversationID: page.id, title: page.title, messages: page.messages)
            beginTurn(id)
        } else {
            restartTurn()
        }
        showAll()
        return true
    }

    /// Ask the stored chat whether the turn still runs. It does not hold up the stream.
    private func checkTurn(_ id: String) {
        guard checkTask == nil else { return }
        let epoch = epoch
        checkTask = Task {
            let page = try? await source.load(limit: 1, before: nil)
            guard epoch == self.epoch, turnID == id else { return }
            checkTask = nil
            guard let page, page.turnID != id, chat.state == .streaming else { return }
            endFollow()
        }
    }

    /// No more events come. The stored chat has the whole answer, or names the next turn.
    private func endFollow() {
        followTask?.cancel()
        checkTask?.cancel()
        (followTask, checkTask) = (nil, nil)
        state.connection = .idle
        turnJustEnded = true
        showTurn()
        requestLoad()
    }

    // MARK: A quiet chat

    /// No stream tells of a turn that begins on another device.
    private func poll() {
        guard isStarted, isStored, followTask == nil, pollTask == nil else { return }
        let epoch = epoch
        pollTask = Task {
            var looks = 0
            while epoch == self.epoch {
                let wait = unseenTurn == nil && stoppedTurn == nil ? ChatPace.quiet : ChatPace.unseenTurn
                do { try await pace.sleep(wait) } catch { return }
                guard epoch == self.epoch else { return }
                do {
                    let page = try await source.load(limit: 1, before: nil)
                    guard epoch == self.epoch else { return }
                    state.isOffline = false
                    looks += 1
                    // Nothing tells of the end of a background command, and a whole page is large.
                    let mustReadCommand = looks % 4 == 0 && hasOpenCommand
                    // A chat with an open failure, or with a lost turn, also loads again.
                    // While a turn runs unseen, earlier messages wait for its end.
                    if page.version == version, page.turnID == unseenTurn, chat.state == .streaming || !ends(page),
                        !mustReadCommand, stoppedTurn == nil, state.phase == .ready,
                        state.failure == nil, chat.state != .lost
                    {
                        continue
                    }
                } catch {
                    guard epoch == self.epoch else { return }
                    guard ChatFailure(error).isNotFound else {
                        if ChatFailure(error) == .unreachable { state.isOffline = true }
                        continue
                    }
                }
                pollTask = nil
                requestLoad()
                return
            }
        }
    }

    private var hasOpenCommand: Bool {
        chat.messages.contains { $0.tools.contains { $0.background && $0.backgroundEnd == nil } }
    }

    // MARK: Rows

    private var runningTurn: String? {
        switch chat.state {
        case .streaming, .lost: turnID
        case .idle: unseenTurn
        case .done, .error, .stopped: nil
        }
    }

    private var turnIndex: Int { chat.messages.lastIndex(where: \.startsTurn) ?? 0 }

    private var ending: ChatEnding? {
        switch chat.state {
        case .idle: failure?.ending
        case .streaming, .done: nil
        case .error: .failed(code: chat.errorCode)
        case .stopped: .cut
        case .lost: .lost
        }
    }

    private func turnRows(_ keys: [String]) -> [ChatRow] {
        let start = turnIndex
        let messages = Array(chat.messages[start...])
        var builder = ChatRowBuilder()
        let place = older.count + start
        for (index, change) in ChatModelChange.all(older + chat.messages) where index >= place {
            builder.modelChanges[index - place] = change
        }
        builder.memo = memo
        builder.approvals = Set(chat.approvals.map(\.id))
        builder.unknown = unknown.map { .init(name: $0.name, message: $0.message - start, afterTools: $0.afterTools) }
        builder.runningSince = chat.state == .streaming || (chat.state == .idle && unseenTurn != nil) ? turnStart : nil
        // The stored chat can have the whole answer of a turn that seemed to fail.
        builder.ending = chat.state == .idle && messages.last.map(ChatRowBuilder.ending) == .some(nil) ? nil : ending
        return builder.rows(messages, keys: keys, isNewest: true)
    }

    private func allRows() -> (earlier: [ChatRow], turn: [ChatRow]) {
        let earlier = older + chat.messages[..<turnIndex]
        let names = keys.keys(older + chat.messages)
        // The newest turn cannot change what comes before it.
        let builder = ChatRowBuilder(modelChanges: ChatModelChange.all(earlier))
        return (
            builder.rows(earlier, keys: Array(names[..<earlier.count]), isNewest: false),
            turnRows(Array(names[earlier.count...]))
        )
    }

    private func showAll() {
        var next = state
        (next.earlierRows, next.turnRows) = allRows()
        show(next)
    }

    private func showTurn() {
        var next = state
        // The turn's first message has an id, so the names do not need the messages before it.
        let messages = chat.messages[turnIndex...]
        if messages.first?.id == nil {
            showAll()
            return
        }
        next.turnRows = turnRows(keys.keys(messages))
        show(next)
    }

    private func show(_ new: State) {
        var next = new
        next.title = chat.title
        next.conversationID = isStored ? chat.conversationID : nil
        next.turnID = runningTurn
        next.approvals = chat.approvals
        next.isWorking = chat.state == .streaming || (chat.state == .idle && unseenTurn != nil)
        next.question = next.isWorking ? nil : chat.messages.last.flatMap(ChatAskedQuestions.init)
        next.end.note(state.turnRows, next.turnRows)
        if chat.state == .error, let ending { failure = (chat.messages.last(where: \.startsTurn)?.id, ending) }
        if next != state { state = next }
    }
}
