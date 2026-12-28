import Foundation

/// The state and actions of the run list. It has no UI types: the view reads `state` and calls the methods.
///
/// The view calls `start()` when the list or the app comes to the front, and `stop()` when it leaves.
@MainActor
public final class RunListModel {
    public struct ControlPrompt: Sendable, Equatable {
        public let run: RunSummary
        public let control: RunControl
    }

    public struct State: Sendable, Equatable {
        public internal(set) var phase = RunPhase.loading
        public internal(set) var filter: RunStatus?
        public internal(set) var search = ""
        /// False while more runs can exist on the server than the list and a search cover.
        public internal(set) var hasAllRuns = false
        public internal(set) var isLoading = false
        /// The last older page failed. The list then asks for it only after a tap, a refresh or a network return.
        public internal(set) var olderFailed = false
        /// The runs are older than the last start or the last failed load.
        public internal(set) var isStale = true
        /// False while the phone has no network. The shell shows the banner for that.
        public internal(set) var hasNetwork = true
        /// No answer came for the last call. The controls are off.
        public internal(set) var isOffline = false
        /// Why the last load failed. The content stays on the screen.
        public internal(set) var failure: RunFailure?
        /// The control that waits for the person's confirmation.
        public internal(set) var prompt: ControlPrompt?
        public internal(set) var busyRunID: String?
        public internal(set) var notice: RunControlNotice?
        var held: [RunSummary] = []

        /// The runs to show, newest first.
        public var runs: [RunSummary] {
            let text = search.trimmingCharacters(in: .whitespacesAndNewlines)
            return held.filter { (filter == nil || $0.status == filter) && (text.isEmpty || $0.matches(text)) }
        }

        public func controls(for run: RunSummary) -> Set<RunControl> {
            isOffline || isStale || busyRunID != nil ? [] : run.controls
        }

        /// It grows with each page, also when the filter hides the new runs.
        public var loadedCount: Int { held.count }

        fileprivate var isSearching: Bool { search.contains { !$0.isWhitespace } }
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    /// Runs before a resume. Nil asks nothing.
    public var requireConsent: RunConsent?

    private static let firstPage = 25

    private let client: RunsClient
    private let me: String
    private let pace: RunPace
    private var pager: RunPager
    private var isStarted = false
    /// Work from an older epoch is out of date, and its answer is dropped.
    private var epoch = 0
    private var loadTask: Task<Void, Never>?
    private var streamTask: Task<Void, Never>?
    private var wantsReload = false
    private var wantsMore = false
    private var isReadingMore = false
    /// The next reload starts the list again, and does not keep the older pages.
    private var replacesList = false
    /// The run whose new state the next reload must bring, also from an older page.
    private var changedRunID: String?
    private var lastReload = Date.distantPast
    // Each lasts over the tasks that it slows down, because a failed load and the stream can start each other.
    private var loadBackoff = RunBackoff()
    private var streamBackoff = RunBackoff()
    private var lastActive: [RunListEvent.Entry]?

    public init(connection: any RunsConnection, me: String, pace: RunPace = .live) {
        client = RunsClient(connection: connection, me: me)
        self.me = me
        self.pace = pace
        pager = RunPager(me: me)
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
        state.hasNetwork = isOnline
        guard state.isOffline == isOnline else { return }
        state.isOffline = !isOnline
        // The load that follows gives a new reason when the server is still out of reach.
        if isOnline, state.failure == .unreachable { state.failure = nil }
        if isOnline, isStarted {
            dropWork()
            requestReload()
        }
    }

    /// Pull to refresh, and the retry of the list. It returns when the list is new.
    public func refresh() async {
        dropWork()
        replacesList = true
        requestReload()
        await loadTask?.value
    }

    public func setFilter(_ filter: RunStatus?) {
        guard filter != state.filter else { return }
        dropWork()
        state.filter = filter
        state.hasAllRuns = false
        state.olderFailed = false
        // The runs that the phone holds stay, so that a filter also shows something with no network.
        pager = RunPager(me: me)
        requestReload()
    }

    /// The server has no search by name, so a search loads the rest of the list, page by page.
    public func setSearch(_ text: String) {
        state.search = text
        if state.isSearching { loadMore(automatic: true) }
    }

    /// Reads the next older page.
    ///
    /// - Parameter automatic: The list asks, and not the person. After a failure this does nothing, because
    ///   the row stays on the screen and nothing would tell the person that the list waits.
    public func loadMore(automatic: Bool = false) {
        guard !state.hasAllRuns, !(automatic && (state.olderFailed || isReadingMore)) else { return }
        if !automatic {
            state.olderFailed = false
            loadBackoff = RunBackoff()
            // A task that waits for the delay of an old failure must not hold back the person.
            if !state.isLoading {
                loadTask?.cancel()
                loadTask = nil
            }
        }
        wantsMore = true
        wantsReload = wantsReload || state.isStale
        runLoads()
    }

    // MARK: Controls

    public func ask(_ control: RunControl, for run: RunSummary) {
        guard state.controls(for: run).contains(control) else { return }
        state.notice = nil
        state.prompt = ControlPrompt(run: run, control: control)
    }

    public func dismissPrompt() {
        state.prompt = nil
    }

    public func dismissNotice() {
        state.notice = nil
    }

    /// Sends a control that the person confirmed.
    ///
    /// The dialog gives its own prompt back. It can clear `state.prompt` before this runs.
    public func confirm(_ prompt: ControlPrompt) async {
        state.prompt = nil
        let id = prompt.run.id
        guard let run = state.held.first(where: { $0.id == id }), state.controls(for: run).contains(prompt.control)
        else {
            state.notice = RunControlNotice(runID: id, control: prompt.control, problem: .stateChanged)
            return
        }
        state.busyRunID = id
        defer { state.busyRunID = nil }
        // The list goes on while the person reads the question, so the check before the send sees the run's state.
        let outcome = await client.send(prompt.control, to: id, consent: requireConsent) {
            state.held.first { $0.id == id }?.controls.contains(prompt.control) == true
        }
        switch outcome {
        case .sent: break
        case .notNow: return
        case .stateChanged:
            state.notice = RunControlNotice(runID: id, control: prompt.control, problem: .stateChanged)
            return
        case .failed(let failure):
            state.notice = RunControlNotice(runID: id, control: prompt.control, problem: .init(failure))
        }
        // Only the server says which state the run has now. Answers from before the control are dropped.
        dropWork()
        changedRunID = id
        requestReload()
        await loadTask?.value
    }

    // MARK: Loading

    /// Only the person, the shell or a control calls it, so the next load does not wait for an old failure.
    private func dropWork() {
        epoch += 1
        loadBackoff = RunBackoff()
        streamBackoff = RunBackoff()
        loadTask?.cancel()
        streamTask?.cancel()
        loadTask = nil
        streamTask = nil
        wantsReload = false
        // The row at the end of the list stays on the screen and does not ask again.
        wantsMore = wantsMore || isReadingMore
        isReadingMore = false
        replacesList = false
        changedRunID = nil
        lastActive = nil
        state.isLoading = false
        state.isStale = true
    }

    private func requestReload() {
        wantsReload = true
        runLoads()
    }

    private func runLoads() {
        guard loadTask == nil else { return }
        let epoch = epoch
        state.isLoading = loadBackoff.delay(at: pace.now()) == 0
        loadTask = Task { await self.loadAll(epoch) }
    }

    private func loadAll(_ epoch: Int) async {
        while wantsReload || wantsMore || (state.isSearching && !state.hasAllRuns && !state.olderFailed) {
            guard await pace.wait(for: loadBackoff), epoch == self.epoch, !Task.isCancelled else { return }
            state.isLoading = true
            let reloads = wantsReload
            wantsReload = false
            if !reloads { (wantsMore, isReadingMore) = (false, true) }
            do {
                let next = reloads ? try await readHead() : try await readOlder()
                guard epoch == self.epoch else { return }
                isReadingMore = false
                if reloads {
                    lastReload = pace.now()
                    // A quiet reload is not the person's refresh, so it allows no new automatic page.
                    if replacesList { state.olderFailed = false }
                    replacesList = false
                    changedRunID = nil
                }
                pager = next
                state.held = next.rows
                state.hasAllRuns = next.reachedEnd
                loadBackoff = RunBackoff()
                state.phase = .ready
                state.failure = nil
                if reloads { state.isStale = false }
                state.isOffline = false
            } catch {
                guard epoch == self.epoch else { return }
                let failure = RunFailure(error)
                if failure == .unreachable { state.isOffline = true }
                state.isStale = true
                state.failure = failure
                if state.held.isEmpty { state.phase = .failed(failure) }
                loadBackoff.failed(at: pace.now())
                if wantsMore || isReadingMore || (state.isSearching && !state.hasAllRuns) { state.olderFailed = true }
                isReadingMore = false
                wantsReload = false
                wantsMore = false
                break
            }
        }
        loadTask = nil
        state.isLoading = false
        follow()
    }

    /// Reads the newest page, and at most one older page for a run that changed. So the cost of a reload
    /// does not grow with the runs that the person loaded.
    private func readHead() async throws -> RunPager {
        var next = replacesList ? RunPager(me: me) : pager
        let limit = next.rows.count > Self.firstPage ? RunsClient.largestPage : Self.firstPage
        let head = try await client.runs(status: state.filter, limit: limit, offset: 0)
        next.mergeHead(head)
        if let id = changedRunID ?? oldRunToCheck(in: next, below: head.rows.count),
            let index = next.index(of: id), index >= head.rows.count
        {
            let offset = max(0, index - RunsClient.largestPage / 2)
            let page = try await client.runs(status: state.filter, limit: RunsClient.largestPage, offset: offset)
            next.update(page, around: id)
        }
        return next
    }

    /// An active run on an older page. One that left the stream comes first: only the list says how it ended.
    private func oldRunToCheck(in pager: RunPager, below count: Int) -> String? {
        let active = pager.rows.dropFirst(count).filter { $0.status.isActive }
        let followed = Set((lastActive ?? []).map(\.id))
        return (active.first { !followed.contains($0.id) } ?? active.first)?.id
    }

    private func readOlder() async throws -> RunPager {
        var pager = pager
        let count = pager.rows.count + 1
        var restarts = 0
        while !pager.reachedEnd, pager.rows.count < count {
            let needed = state.isSearching ? RunsClient.largestPage : max(Self.firstPage, count - pager.rows.count)
            let limit = min(RunsClient.largestPage, needed)
            let page = try await client.runs(status: state.filter, limit: limit, offset: pager.requestOffset)
            // A list that changes on each read must still end, so the third restart takes what it gets.
            if !pager.append(page, checkOverlap: restarts < 3) {
                restarts += 1
                pager = RunPager(me: me)
            }
        }
        return pager
    }

    // MARK: Live updates

    private var hasActiveRun: Bool { state.held.contains { $0.status.isActive } }

    private func follow() {
        guard isStarted, streamTask == nil, hasActiveRun else { return }
        let epoch = epoch
        streamTask = Task { await self.followActiveRuns(epoch) }
    }

    private func followActiveRuns(_ epoch: Int) async {
        while epoch == self.epoch, hasActiveRun {
            guard await pace.wait(for: streamBackoff), epoch == self.epoch else { return }
            let openedAt = pace.now()
            do {
                for try await event in try await client.activeRuns() {
                    guard epoch == self.epoch else { return }
                    handle(event)
                }
            } catch {
                guard epoch == self.epoch else { return }
                if RunFailure(error) == .unreachable { state.isOffline = true }
            }
            guard epoch == self.epoch else { return }
            // After "idle" the reload can still show an active run, so the wait also applies there.
            streamBackoff.streamEnded(openedAt: openedAt, now: pace.now())
        }
        if epoch == self.epoch { streamTask = nil }
    }

    private func handle(_ event: RunListEvent) {
        state.isOffline = false
        guard case .active(let entries) = event else {
            lastActive = []
            requestReload()
            return
        }
        let changed = entries != lastActive
        lastActive = entries
        let status = Dictionary(entries.map { ($0.id, $0.status) }, uniquingKeysWith: { first, _ in first })
        if state.held.contains(where: { row in status[row.id].map { $0 != row.status } ?? false }) {
            for index in state.held.indices {
                if let new = status[state.held[index].id] { state.held[index].status = new }
            }
            pager.setStatus(status)
        }
        // No stream says when a run can pause, or how it ended.
        if changed || state.isStale || pace.now().timeIntervalSince(lastReload) >= RunPace.quietReload {
            requestReload()
        }
    }
}
