import Foundation

/// What this phone knows about the agent's changes in one chat. It lives as long as the setup.
struct RunSetupPatchRecord: Codable, Sendable, Equatable {
    /// The tool calls whose change is in the setup, or must not go into it.
    var handled: Set<String> = []
    /// The revision of the setup that this phone read or saved last.
    var revision: Int
    /// The parts of that setup. After a save with no answer, also the parts of the save: it can be there.
    var known: [[RunSetupState.Part: String]]
    var unsaved: [RunSetupUnsaved] = []
    var otherDeviceWon = false
    var usedAt: Date
}

/// What the agent's changes make of the stored setup.
///
/// The web page of the same chat puts the same changes into the setup, but only while it is open. Nothing on
/// the server says which changes it took. So the phone compares three things for each part: the setup that it
/// knew before the turn, the stored setup, and the change.
struct RunSetupPatchPlan: Sendable {
    let revision: Int
    /// The run started or the setup was deleted, so the chat has no setup to change.
    let isOver: Bool
    private(set) var before: [RunSetupState.Part: String] = [:]
    private(set) var after: [RunSetupState.Part: String] = [:]
    private(set) var unsaved: [RunSetupUnsaved] = []
    /// Another device changed a part after the agent, so the agent's value did not go in.
    private(set) var otherDeviceWon = false
    var save: RunSetupRequest?

    init(endedAt revision: Int) {
        self.revision = revision
        isOver = true
    }

    /// - Parameter changedAt: When a device last saved the setup; `nil` when there is none.
    init(
        _ patches: [RunSetupPatch], after record: RunSetupPatchRecord?, state: inout [String: Any], revision: Int,
        changedAt: Date?
    ) {
        self.revision = revision
        isOver = false
        var setup = RunSetupState(state)
        before = setup.values
        var open = patches[...]
        var kept: Set<RunSetupState.Part> = []
        if let changedAt {
            if let record {
                if record.revision != revision {
                    let foreign = Self.foreign(before, record)
                    if let last = patches.lastIndex(where: { Self.holds(setup, $0, in: foreign.parts) }) {
                        // The open web page takes the changes in their order, so it has the earlier ones too.
                        open = patches[(last + 1)...]
                    } else if foreign.wentBack {
                        open = []
                    }
                    kept = foreign.parts
                }
            } else {
                // This phone sees the chat for the first time. A setup that was saved after the message has the
                // answer to it: from the open web page, or from an earlier installation of this app.
                open = patches.filter { $0.turnBegan.map { $0 > changedAt } ?? false }[...]
            }
        }
        for patch in open {
            let parts = RunSetupState.parts(of: patch)
            var kept = kept
            if !kept.isDisjoint(with: ["repository", "repo_branch"]) {
                // The agent wrote its files for another tree.
                kept.formUnion(["repository", "repo_branch", "workspace_base", "workspace_deleted"])
                kept.formUnion(parts.filter(RunSetupState.isDraftFile))
            }
            if !kept.isDisjoint(with: parts) { otherDeviceWon = true }
            setup.apply(patch, keeping: kept)
        }
        after = setup.values
        unsaved = setup.unsaved
        state = setup.json
    }

    /// The parts that another device changed. `wentBack`: it saved, but the setup is as before, so it took the
    /// agent's change and then the person took it back.
    private static func foreign(
        _ now: [RunSetupState.Part: String], _ record: RunSetupPatchRecord
    ) -> (parts: Set<RunSetupState.Part>, wentBack: Bool) {
        let names = Set(record.known.flatMap(\.keys)).union(now.keys)
        let parts = names.filter { name in !record.known.contains { $0[name] == now[name] } }
        let wentBack = now[RunSetupState.whole] == record.known.first?[RunSetupState.whole]
        return (parts.subtracting([RunSetupState.whole]), wentBack)
    }

    /// Whether another device put this change into the setup.
    private static func holds(_ setup: RunSetupState, _ patch: RunSetupPatch, in foreign: Set<String>) -> Bool {
        let parts = RunSetupState.parts(of: patch).intersection(foreign)
        guard !parts.isEmpty else { return false }
        var patched = setup
        patched.apply(patch)
        let (old, new) = (setup.values, patched.values)
        return parts.contains { old[$0] == new[$0] }
    }
}

/// Puts the changes of the setup agent into the stored setup, each one time. The phone does it by itself: the
/// server only checks a change and gives it to the chat.
///
/// The view tells each state of the chat. `RunSetupFlow` calls `open()` and `close()`.
@MainActor
public final class RunSetupPatches {
    public enum Status: Sendable, Equatable {
        /// The chat did not load yet.
        case unknown
        case saved
        case saving
        /// Another device or the agent holds the setup. The phone tries again by itself.
        case waiting(RunSetupLease)
        case failed(RunSetupProblem)
    }

    public struct State: Sendable, Equatable {
        public internal(set) var status = Status.unknown
        /// A turn runs, so more changes can come.
        public internal(set) var isAgentWorking = false
        /// What the agent changed and a phone may not write.
        public internal(set) var unsaved: [RunSetupUnsaved] = []
        /// Another device changed the same parts, and its values stay.
        public internal(set) var otherDeviceWon = false

        /// All that the agent changed is in the stored setup.
        public var isDone: Bool { status == .saved && !isAgentWorking }
    }

    public private(set) var state = State() {
        didSet { if state != oldValue { onChange?(state) } }
    }
    var onChange: ((State) -> Void)?

    public let conversationID: String
    private let client: RunSetupClient
    private let store: RunSetupStore
    private let pace: RunSetupPace
    private let now: () -> Date
    private let pick: RunSetupPick?
    private var record: RunSetupPatchRecord?
    /// The changes that are not in the setup yet, oldest first.
    private var queue: [RunSetupPatch] = []
    private var ended: Set<String> = []
    private var isOpen = false
    /// The phone must read the setup again before the next turn changes it.
    private var needsLook = false
    private var work: Task<Void, Never>?
    /// Why the last save failed.
    private var failure: RunSetupFailure?
    /// Sends that wait for the end of the work, or for its first wait.
    private var waiters: [CheckedContinuation<Void, Never>] = []

    /// - Parameter pick: The repository of a new setup. The agent knows it from the chat, and the server drops a
    ///   write of a value that the agent knows, so no patch brings it.
    public init(
        conversationID: String, pick: RunSetupPick? = nil, connection: any RunSetupConnection, store: RunSetupStore,
        pace: RunSetupPace = .live,
        now: @escaping () -> Date = Date.init
    ) {
        self.conversationID = conversationID
        client = RunSetupClient(connection: connection)
        self.store = store
        self.pace = pace
        self.now = now
        let open = store.openSetup
        self.pick = pick ?? (open?.conversationID == conversationID ? open?.pick : nil)
        record = store.patchRecord(conversationID)
        state.unsaved = record?.unsaved ?? []
        state.otherDeviceWon = record?.otherDeviceWon ?? false
    }

    public func open() {
        isOpen = true
        store.openSetup = RunSetupOpen(conversationID: conversationID, pick: pick)
        // The person can have changed the setup since then, here on the review or on another device.
        if state.status != .unknown, !state.isAgentWorking { needsLook = true }
        run()
    }

    /// A save that is on its way still ends.
    public func close() { isOpen = false }

    /// The chat of the setup changed.
    public func follow(_ chat: ChatModel.State) {
        guard chat.conversationID == conversationID, chat.phase == .ready else { return }
        let isFirst = state.status == .unknown
        let new = newPatches(chat.rows)
        // The setup as it is before the agent works: later differences are from another device. The phone must
        // not read it in a turn that it did not see from the start, because a web page can be ahead there.
        let isWorking = chat.isWorking || chat.hasLostTurn
        if isWorking ? !isFirst && !state.isAgentWorking : isFirst { needsLook = true }
        state.isAgentWorking = isWorking
        queue += new
        if isFirst { state.status = .saved }
        if !new.isEmpty || needsLook { run() }
    }

    /// What the agent reads of the setup at the start of a turn. Each change of an earlier turn is saved first.
    func agentFields(_ chat: ChatModel.State) async throws -> [String: ChatJSON]? {
        // The view can be late with the newest state of the chat.
        follow(chat)
        guard !chat.hasLostTurn else { throw RunSetupFailure.unreachable }
        run()
        while work != nil, !isWaiting { await withCheckedContinuation { waiters.append($0) } }
        // Another device holds the setup, so nobody knows yet what it will be.
        if isWaiting { throw RunSetupFailure.refused(status: 409, code: "wizard.setup_draft.locked") }
        guard queue.isEmpty else { throw failure ?? .unreachable }
        return try await client.agentFields(conversationID, account: store.account, pick: pick)
    }

    /// Repeats a failed save.
    public func retry() { run() }

    /// The person read which parts are not in the setup.
    public func dismissNotes() {
        (state.unsaved, state.otherDeviceWon) = ([], false)
        guard var record else { return }
        (record.unsaved, record.otherDeviceWon) = ([], false)
        keep(record)
    }

    private func newPatches(_ rows: [ChatRow]) -> [RunSetupPatch] {
        let done = ended.union(record?.handled ?? []).union(queue.map(\.id))
        var replies: [[RunSetupPatch]] = []
        var turnBegan: Date?
        for row in rows {
            switch row.content {
            case let .user(message): turnBegan = message.createdAt
            case let .work(work): replies.append(RunSetupPatch.patches(work, turnBegan: turnBegan))
            default: break
            }
        }
        // The person can load older messages. Their changes are older than the ones that this phone knows.
        let first = replies.firstIndex { $0.contains { done.contains($0.id) } } ?? 0
        return replies[first...].joined().filter { !done.contains($0.id) }
    }

    // MARK: Work

    private func run() {
        guard work == nil, isOpen, state.status != .unknown, needsLook || !queue.isEmpty else { return }
        work = Task {
            await self.save()
            self.work = nil
            self.wakeWaiters()
            // A change that came at the end.
            if case .failed = self.state.status { return }
            self.run()
        }
    }

    private func wakeWaiters() {
        waiters.forEach { $0.resume() }
        waiters = []
    }

    private func save() async {
        var conflicts = 0
        while isOpen, needsLook || !queue.isEmpty {
            let batch = queue
            if !batch.isEmpty, !isWaiting { state.status = .saving }
            do {
                let plan = try await client.plan(
                    batch, after: record, in: conversationID, account: store.account,
                    pick: pick, writer: store.writer, now: now())
                guard let save = plan.save else {
                    finish(batch, plan, revision: plan.revision)
                    continue
                }
                let lease = try await client.lease(conversationID, writer: store.writer)
                guard lease == .held else {
                    await wait(lease)
                    continue
                }
                // On the disk before the request goes out: the answer can get lost, or the app can end.
                let old = record
                var sent = record ?? RunSetupPatchRecord(revision: plan.revision, known: [plan.before], usedAt: now())
                sent.known.append(plan.after)
                keep(sent)
                do {
                    let answer = try await client.save(save)
                    if answer.changed {
                        finish(batch, plan, revision: answer.revision)
                        continue
                    }
                } catch {
                    if !RunSetupFailure(error).leavesResultOpen { keep(old) }
                    throw error
                }
                keep(old)
                conflicts += 1
                // Two devices that both save all the time must not keep the phone busy without an end.
                if conflicts == 5 { throw RunSetupFailure.refused(status: 409, code: "wizard.setup_draft.changed") }
            } catch {
                failure = RunSetupFailure(error)
                let problem = RunSetupProblem(RunSetupFailure(error))
                if problem == .openOnAnotherDevice {
                    await wait(.otherDevice)
                    continue
                }
                // Without a look, the phone still knows an older setup. Nobody waits for it.
                needsLook = false
                state.status = batch.isEmpty ? .saved : .failed(problem)
                return
            }
        }
    }

    var isBusy: Bool { work != nil }

    private var isWaiting: Bool {
        if case .waiting = state.status { true } else { false }
    }

    private func wait(_ lease: RunSetupLease) async {
        state.status = .waiting(lease)
        wakeWaiters()
        try? await pace.sleep(5)
    }

    private func finish(_ batch: [RunSetupPatch], _ plan: RunSetupPatchPlan, revision: Int) {
        let ids = Set(batch.map(\.id))
        ended.formUnion(ids)
        queue.removeAll { ids.contains($0.id) }
        needsLook = false
        state.status = queue.isEmpty ? .saved : .saving
        guard !plan.isOver else {
            record = nil
            store.endSetup(conversationID)
            return
        }
        for part in plan.unsaved where !state.unsaved.contains(part) { state.unsaved.append(part) }
        if plan.otherDeviceWon { state.otherDeviceWon = true }
        var new = RunSetupPatchRecord(revision: revision, known: [plan.after], usedAt: now())
        new.handled = (record?.handled ?? []).union(ids)
        (new.unsaved, new.otherDeviceWon) = (state.unsaved, state.otherDeviceWon)
        keep(new)
    }

    private func keep(_ record: RunSetupPatchRecord?) {
        self.record = record
        store.keepPatches(record, conversationID: conversationID)
    }
}

extension RunSetupPatch {
    /// The changes of one reply, in the order in which the agent made them.
    static func patches(_ work: ChatWork, turnBegan: Date?) -> [RunSetupPatch] {
        func ended(_ row: ChatToolRow) -> [RunSetupPatch] {
            // A script can make changes by its own calls.
            let children = row.children.flatMap(ended)
            guard row.call.status != .pending, row.call.status != .running,
                let fields = row.call.result.object?["wizard_state"]?.object, !fields.isEmpty
            else { return children }
            return children + [RunSetupPatch(id: row.id, turnBegan: turnBegan, fields: fields)]
        }
        return work.items.flatMap { item -> [RunSetupPatch] in
            guard case let .tool(row) = item else { return [] }
            return ended(row)
        }
    }
}

extension ChatModel.State {
    /// The end of the newest turn is not here, so it can have changes that nobody saw. The next load brings them.
    fileprivate var hasLostTurn: Bool { turnRows.last?.content == .ending(.lost) }
}
