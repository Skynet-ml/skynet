import Foundation

/// The state and actions of one run's page. It has no UI types: the view reads `state` and calls the methods.
///
/// The view calls `start()` when the page or the app comes to the front, and `stop()` when the page
/// closes or the app goes to the background. The page keeps its content between the two.
@MainActor
public final class RunDetailModel {
    public enum LogPhase: Sendable, Equatable {
        case idle, live, reconnecting, ended
    }

    /// The file that the person opened last.
    public struct OpenedFile: Sendable, Equatable {
        public let file: RunFiles.File
        public internal(set) var content = RunPart<RunFileContent>()
    }

    public struct State: Sendable, Equatable {
        public internal(set) var phase = RunPhase.loading
        public internal(set) var run: RunDetail?
        public internal(set) var logPhase = LogPhase.idle
        /// The content is older than the last start or the last failed load.
        public internal(set) var isStale = true
        /// False while the phone has no network. The shell shows the banner for that.
        public internal(set) var hasNetwork = true
        /// No answer came for the last call. The controls are off.
        public internal(set) var isOffline = false
        /// Why the last load failed. The content stays on the screen.
        public internal(set) var failure: RunFailure?
        /// When the server gave `run`, for the time of a run that still works.
        public internal(set) var loadedAt = Date.distantPast
        /// The control that waits for the person's confirmation.
        public internal(set) var prompt: RunControl?
        public internal(set) var busy: RunControl?
        public internal(set) var notice: RunControlNotice?
        public internal(set) var usage = RunPart<RunUsage>()
        public internal(set) var candidates = RunPart<[RunCandidate]>()
        public internal(set) var files = RunPart<RunFiles>()
        public internal(set) var opened: OpenedFile?
        var log = RunLog()

        public var logLines: [RunLogLine] { log.lines }

        /// The controls that the server allows now. With old or no state the answer is none.
        public var controls: Set<RunControl> {
            guard let run, !isOffline, !isStale, busy == nil else { return [] }
            return run.controls
        }
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    /// Runs before a resume. Nil asks nothing.
    public var requireConsent: RunConsent?

    public let runID: String
    private let me: String
    private let client: RunsClient
    private let pace: RunPace
    private var isStarted = false
    private var isLogVisible = false
    /// Work from an older epoch is out of date, and its answer is dropped.
    private var epoch = 0
    private var loadTask: Task<Void, Never>?
    private var updatesTask: Task<Void, Never>?
    private var logTask: Task<Void, Never>?
    private var wantsLoad = false
    private var wantsWholeRun = false
    // Each lasts over the tasks that it slows down, because a failed load and a stream can start each other.
    private var loadBackoff = RunBackoff()
    private var updatesBackoff = RunBackoff()
    private var logBackoff = RunBackoff()
    /// The server ended the log while the page showed an open state. A tick must not open it at once again.
    private var logEndedAt: Date?
    private var tickNumber = 0
    private var lastTick: RunTick?
    private var serverLogCount = 0
    private var usageLoad = 0
    private var candidatesLoad = 0
    private var filesLoad = 0
    /// The changes that `state.files` has.
    private var filesChanges: [RunFileChange]?
    private var openTask: Task<Void, Never>?
    private var openLoad = 0

    public init(runID: String, connection: any RunsConnection, me: String, pace: RunPace = .live) {
        self.runID = runID
        self.me = me
        self.pace = pace
        client = RunsClient(connection: connection, me: me)
    }

    public func start() {
        guard !isStarted else { return }
        isStarted = true
        restart()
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
        if isOnline, isStarted { restart() }
    }

    /// Pull to refresh, and the retry of a failed first load.
    public func refresh() async {
        restart()
        await loadTask?.value
    }

    /// The log stream is open only while the person looks at the log.
    public func setLogVisible(_ isVisible: Bool) {
        isLogVisible = isVisible
        if isVisible { followLog() } else { closeLog(.idle) }
    }

    // MARK: Controls

    public func ask(_ control: RunControl) {
        guard state.controls.contains(control) else { return }
        state.notice = nil
        state.prompt = control
    }

    public func dismissPrompt() {
        state.prompt = nil
    }

    public func dismissNotice() {
        state.notice = nil
    }

    /// Sends a control that the person confirmed.
    ///
    /// The dialog gives its own control back. It can clear `state.prompt` before this runs.
    public func confirm(_ control: RunControl) async {
        state.prompt = nil
        guard state.controls.contains(control) else {
            state.notice = RunControlNotice(runID: runID, control: control, problem: .stateChanged)
            return
        }
        state.busy = control
        defer { state.busy = nil }
        let outcome = await client.send(control, to: runID, consent: requireConsent) {
            state.run?.controls.contains(control) == true
        }
        switch outcome {
        case .sent: break
        case .notNow: return
        case .stateChanged:
            state.notice = RunControlNotice(runID: runID, control: control, problem: .stateChanged)
            return
        case .failed(let failure):
            state.notice = RunControlNotice(runID: runID, control: control, problem: .init(failure))
        }
        // Only the server says which state the run has now. Answers from before the control are dropped.
        restart()
        await loadTask?.value
    }

    // MARK: Parts that load on demand

    public func loadUsage() async {
        usageLoad += 1
        let load = usageLoad
        state.usage.isLoading = true
        let result = await attempt { try await self.client.usage(self.runID) }
        if load == usageLoad { Self.finish(&state.usage, result) }
    }

    public func loadCandidates() async {
        candidatesLoad += 1
        let load = candidatesLoad
        state.candidates.isLoading = true
        let result = await attempt { try await self.client.candidates(self.runID) }
        if load == candidatesLoad { Self.finish(&state.candidates, result) }
    }

    /// Loads the file list of the best version. The changed files show at once and need no request.
    ///
    /// - Parameter again: Loads also a list that is complete. The list is at a fixed commit, so only the
    ///   person can ask for this.
    public func loadFiles(again: Bool = false) async {
        let changes: [RunFileChange]
        switch state.run?.best {
        case .changes(let made): changes = made
        case .startingPoint: changes = []
        default: return
        }
        if filesChanges != changes {
            filesChanges = changes
            state.files.value = RunFiles(changes: changes)
        } else if !again, state.files.value?.isComplete == true {
            return
        }
        filesLoad += 1
        let load = filesLoad
        state.files.isLoading = true
        let result = await attempt { try await self.client.files(self.runID, changes: changes) }
        if load == filesLoad { Self.finish(&state.files, result) }
    }

    /// Opens a file, or loads it again. The answer for a file that was open before is dropped.
    public func open(_ file: RunFiles.File) {
        openTask?.cancel()
        openLoad += 1
        let load = openLoad
        state.opened = OpenedFile(file: file, content: RunPart(isLoading: true))
        openTask = Task {
            let result = await attempt { try await self.client.file(self.runID, file) }
            guard load == openLoad, var opened = state.opened else { return }
            Self.finish(&opened.content, result)
            state.opened = opened
        }
    }

    private func attempt<Value: Sendable>(
        _ load: () async throws -> Value
    ) async -> Result<Value, RunFailure> {
        do {
            return .success(try await load())
        } catch {
            return .failure(RunFailure(error))
        }
    }

    private static func finish<Value>(_ part: inout RunPart<Value>, _ result: Result<Value, RunFailure>) {
        part.isLoading = false
        switch result {
        case .success(let value):
            part.value = value
            part.failure = nil
        case .failure(let failure):
            // A part that closes cancels its load. That is not a failure.
            if !Task.isCancelled { part.failure = failure }
        }
    }

    // MARK: Loading

    private func dropWork() {
        epoch += 1
        loadTask?.cancel()
        updatesTask?.cancel()
        loadTask = nil
        updatesTask = nil
        wantsLoad = false
        closeLog(.idle)
        state.isStale = true
    }

    /// Closes everything, loads the state, and opens the streams again when the page is in front.
    ///
    /// Only the person, the shell or a control calls it, so it does not wait for an old failure.
    private func restart() {
        dropWork()
        loadBackoff = RunBackoff()
        updatesBackoff = RunBackoff()
        logBackoff = RunBackoff()
        // A run that restarted on the web has new rows at the old positions, so a delta is not safe here.
        requestLoad(whole: true)
    }

    private func requestLoad(whole: Bool = false) {
        wantsLoad = true
        wantsWholeRun = wantsWholeRun || whole
        guard loadTask == nil else { return }
        let epoch = epoch
        loadTask = Task { await self.loadAll(epoch) }
    }

    private func loadAll(_ epoch: Int) async {
        while wantsLoad {
            guard await pace.wait(for: loadBackoff), epoch == self.epoch else { return }
            wantsLoad = false
            let whole = wantsWholeRun || state.run == nil
            wantsWholeRun = false
            let startTick = tickNumber
            do {
                let answer = try await client.run(
                    runID,
                    sinceProgress: whole ? nil : state.run?.progress.count,
                    sinceLog: whole ? nil : serverLogCount)
                guard epoch == self.epoch else { return }
                state.isOffline = false
                guard isOwnRun(username: answer.run.username, role: answer.run.role, me: me) else {
                    showNotFound()
                    return
                }
                // A tick that came during the load is the newer state. When it changed the state, it also
                // asked for the next load.
                apply(answer, newerLive: tickNumber > startTick ? lastTick?.live : nil)
            } catch {
                guard epoch == self.epoch else { return }
                let failure = RunFailure(error)
                if failure.isNotFound {
                    showNotFound()
                    return
                }
                if failure == .unreachable { state.isOffline = true }
                state.isStale = true
                state.failure = failure
                if state.run == nil { state.phase = .failed(failure) }
                loadBackoff.failed(at: pace.now())
                wantsLoad = false
                break
            }
        }
        loadTask = nil
        followUpdates()
        followLog()
    }

    private func showNotFound() {
        dropWork()
        state.run = nil
        state.log = RunLog()
        state.phase = .notFound
    }

    private func apply(_ answer: RunDetailAnswer, newerLive: RunLive?) {
        var run = answer.run
        let held = state.run?.progress ?? []
        run.progress = held.prefix(answer.progressOffset) + answer.progress
        if let newerLive { run.live = newerLive }
        state.run = run
        serverLogCount = answer.logCount
        if answer.isWholeLog {
            if state.log.replace(with: answer.log), logTask != nil { closeLog(.reconnecting) }
        } else {
            state.log.appendDelta(answer.log)
        }
        state.loadedAt = pace.now()
        state.failure = nil
        loadBackoff = RunBackoff()
        state.phase = .ready
        state.isStale = false
    }

    // MARK: Status stream

    private func followUpdates() {
        // A final run needs no stream. With old state the stream brings the page back after a failed load.
        guard isStarted, updatesTask == nil, let run = state.run, !run.status.isFinal || state.isStale else { return }
        let epoch = epoch
        updatesTask = Task { await self.readUpdates(epoch) }
    }

    private func readUpdates(_ epoch: Int) async {
        while epoch == self.epoch {
            guard await pace.wait(for: updatesBackoff), epoch == self.epoch else { return }
            let openedAt = pace.now()
            do {
                for try await event in try await client.updates(runID) {
                    guard epoch == self.epoch else { return }
                    state.isOffline = false
                    switch event {
                    case .tick(let tick): apply(tick)
                    case .unreadable: requestLoad()
                    case .ended:
                        updatesTask = nil
                        updatesBackoff.streamEnded(openedAt: openedAt, now: pace.now())
                        // The last read takes the whole log, because the log stream can be closed.
                        requestLoad(whole: true)
                        return
                    }
                }
            } catch {
                guard epoch == self.epoch else { return }
                switch RunFailure(error) {
                case .unreachable: state.isOffline = true
                case .refused(let status, _) where [401, 403, 404].contains(status):
                    // A retry does not help. The load gives the reason, and it opens no new stream.
                    requestLoad()
                    return
                default: break
                }
            }
            guard epoch == self.epoch else { return }
            updatesBackoff.streamEnded(openedAt: openedAt, now: pace.now())
        }
    }

    private func apply(_ tick: RunTick) {
        let before = lastTick
        lastTick = tick
        tickNumber += 1
        guard let held = state.run else { return }
        if held.live != tick.live { state.run?.live = tick.live }
        if held.status != tick.live.status { logEndedAt = nil }
        let restarted =
            before.map { tick.progressCount < $0.progressCount || tick.logCount < $0.logCount } ?? false
        if restarted {
            requestLoad(whole: true)
        } else if tick.live.status.isFinal {
            // The "done" event follows and asks for the last load.
        } else if held.status != tick.live.status || state.isStale || tick.progressCount > held.progress.count {
            requestLoad()
        } else if held.needsPauseCheck, pace.now().timeIntervalSince(state.loadedAt) >= RunPace.quietReload {
            // No stream says when a run can pause.
            requestLoad()
        }
        followLog()
    }

    // MARK: Log stream

    private func followLog() {
        guard isStarted, isLogVisible, logTask == nil, !state.isStale, let run = state.run, !run.status.endsLog
        else { return }
        if let logEndedAt, pace.now().timeIntervalSince(logEndedAt) < RunPace.quietReload { return }
        let epoch = epoch
        logEpoch += 1
        let logEpoch = logEpoch
        logTask = Task { await self.readLog(epoch, logEpoch) }
    }

    /// The log stream also closes on its own, when the person leaves the log.
    private var logEpoch = 0

    private func closeLog(_ phase: LogPhase) {
        logEpoch += 1
        logTask?.cancel()
        logTask = nil
        logEndedAt = phase == .ended ? pace.now() : nil
        state.logPhase = phase
    }

    private func readLog(_ epoch: Int, _ logEpoch: Int) async {
        var isCurrent: Bool { epoch == self.epoch && logEpoch == self.logEpoch }
        while isCurrent {
            guard await pace.wait(for: logBackoff), isCurrent else { return }
            let openedAt = pace.now()
            do {
                let events = try await client.log(runID, after: state.log.resumeAfter)
                guard isCurrent else { return }
                state.logPhase = .live
                for try await event in events {
                    guard isCurrent else { return }
                    switch event {
                    case .lines(let lines): state.log.appendStreamed(lines)
                    case .ended:
                        closeLog(.ended)
                        return
                    }
                }
            } catch {
                guard isCurrent else { return }
                if case .refused(let status, _) = RunFailure(error), [401, 403, 404].contains(status) {
                    // A retry does not help, and the detail load reports the reason.
                    state.logPhase = .ended
                    return
                }
            }
            guard isCurrent else { return }
            state.logPhase = .reconnecting
            logBackoff.streamEnded(openedAt: openedAt, now: pace.now())
        }
    }
}
