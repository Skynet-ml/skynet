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

    /// Pull to refresh. It returns when the list is new.
    public func refresh() async {
        dropWork()
        requestReload()
        await loadTask?.value
    }

    public func setFilter(_ filter: RunStatus?) {
        guard filter != state.filter else { return }
        dropWork()
        state.filter = filter
        state.hasAllRuns = false
        // The runs that the phone holds stay, so that a filter also shows something with no network.
        pager = RunPager(me: me)
        requestReload()
    }

    /// The server has no search by name, so a search loads the rest of the list, page by page.
    public func setSearch(_ text: String) {
        state.search = text
        if state.isSearching { loadMore() }
    }

    /// The view calls this when the last row appears.
    public func loadMore() {
        guard !state.hasAllRuns else { return }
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
        dropWork()
        do {
            try await client.send(prompt.control, to: id)
        } catch {
            state.notice = RunControlNotice(runID: id, control: prompt.control, problem: .init(RunFailure(error)))
        }
        // Only the server says which state the run has now. Answers from before the control are dropped.
        dropWork()
        requestReload()
        await loadTask?.value
        state.busyRunID = nil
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
        wantsMore = false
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
        while wantsReload || wantsMore || (state.isSearching && !state.hasAllRuns) {
            guard await pace.wait(for: loadBackoff), epoch == self.epoch else { return }
            state.isLoading = true
            let reloads = wantsReload
            wantsReload = false
            if !reloads { wantsMore = false }
            do {
                let next =
                    reloads
                    ? try await read(from: RunPager(me: me), until: max(Self.firstPage, state.held.count))
                    : try await read(from: pager, until: pager.rows.count + 1)
                guard epoch == self.epoch else { return }
                if reloads { lastReload = pace.now() }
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
                wantsReload = false
                wantsMore = false
                break
            }
        }
        loadTask = nil
        state.isLoading = false
        follow()
    }

    private func read(from start: RunPager, until count: Int) async throws -> RunPager {
        var pager = start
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
        }
        // No stream says when a run can pause, or how it ended.
        if changed || state.isStale || pace.now().timeIntervalSince(lastReload) >= RunPace.quietReload {
            requestReload()
        }
    }
}
