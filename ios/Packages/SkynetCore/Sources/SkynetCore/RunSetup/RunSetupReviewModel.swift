import Foundation

/// The review of one setup, and its start. The view reads `state` and calls the methods.
///
/// The view calls `open()` when the review or the app comes to the front, and `close()` when it leaves.
/// While it is open, the phone holds the edit lease of the setup, as a page of the web app does.
@MainActor
public final class RunSetupReviewModel {
    public enum Phase: Sendable, Equatable {
        case loading
        case ready
        case failed(RunSetupProblem)
        /// The chat has no setup. It was started or deleted on another device.
        case noSetup
    }

    public enum Notice: Sendable, Equatable {
        /// Another device or the agent changed the setup. The person must review it again.
        case setupChanged
        /// No answer to a change. The review shows what the server has.
        case changeUnconfirmed
        /// No answer to a start, so the run may exist. A new slide sends the same request.
        case startUnconfirmed
        case problem(RunSetupProblem)
    }

    public enum Work: Sendable, Equatable {
        case change, start
    }

    public struct State: Sendable, Equatable {
        public internal(set) var phase = Phase.loading
        public internal(set) var review: RunSetupReview?
        /// Who pays, by the role of the model. A role with no entry has no choice yet.
        public internal(set) var payments: [String: RunSetupPayment] = [:]
        public internal(set) var limitCents: Int?
        public internal(set) var options: RunSetupOptions?
        public internal(set) var optionsProblem: RunSetupProblem?
        public internal(set) var lease = RunSetupLease.unknown
        public internal(set) var isOffline = false
        /// A newer review can exist.
        public internal(set) var isStale = true
        public internal(set) var busy: Work?
        /// The person slid to start, and the question about the outside AI services has no answer yet.
        public internal(set) var isAsking = false
        public internal(set) var notice: Notice?
        /// A start with an open result. While it is set, nothing can change and only the same start can go out.
        public internal(set) var pendingStart: RunSetupPendingStart?
        public internal(set) var startedRunID: String?
        /// `nil` when it did not load. The server then decides.
        var balanceCents: Int?

        public var blockers: [RunSetupBlocker] {
            guard let review else { return [] }
            var blockers = review.missing.map { RunSetupBlocker.missing($0) }
            blockers += review.desktopParts.map { .onComputer($0) }
            for model in review.models {
                switch payments[model.role] {
                case nil: blockers.append(.choosePayment(role: model.role))
                case .credit:
                    // The server offers no credit for an empty balance, which has its own words below.
                    if !model.choices.contains(.credit), (balanceCents ?? 1) > 0 {
                        blockers.append(.creditFails(role: model.role))
                    }
                case .key(let provider):
                    if !model.choices.contains(.key(provider: provider)) {
                        blockers.append(.keyFails(role: model.role, provider: provider))
                    }
                }
            }
            if let problem = review.repositoryProblem { blockers.append(.repository(problem)) }
            if let balanceCents, balanceCents <= 0 {
                // A run with a key also uses the balance, for the sandbox.
                blockers.append(.balanceEmpty)
            } else if let limitCents, let balanceCents, limitCents > balanceCents {
                blockers.append(.limitAboveBalance)
            }
            if limitCents == nil { blockers.append(.limitMissing) }
            return blockers
        }

        public var canChange: Bool {
            phase == .ready && lease == .held && !isOffline && !isStale && busy == nil && !isAsking
                && pendingStart == nil && startedRunID == nil
        }

        /// Also true for a repeat of a start that got no answer.
        public var canStart: Bool {
            guard startedRunID == nil, busy == nil, !isAsking else { return false }
            return pendingStart != nil || (canChange && blockers.isEmpty)
        }
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    /// A run sends the setup to outside AI services. `nil` asks nothing, and the server then decides.
    var requireConsent: RunConsent?
    var onNeedsGitHub: (() -> Void)?
    /// The start screen no longer shows what the server has.
    var onReviewAgain: (() -> Void)?
    var onStarted: ((String) -> Void)?

    public let conversationID: String
    private let client: RunSetupClient
    private let writer: String
    private let store: RunSetupStore
    private let pick: RunSetupPick?
    private let pace: RunSetupPace
    private let newKey: () -> String
    /// One key for each review. The same key goes out again only with the same request.
    private var key: String
    /// Work from an older epoch is out of date, and its answer is dropped.
    private var epoch = 0
    private var loadNumber = 0
    private var optionsNumber = 0
    private var leaseTask: Task<Void, Never>?

    /// - Parameters:
    ///   - writer: The lease id of this installed app: letters, digits, `-` and `_`, 64 at most. The app
    ///     keeps one, because a new id must wait for the end of the old id's lease.
    ///   - store: Keeps the payers and the limit that the person chose. The next review of this chat needs them.
    ///   - pick: The repository of a new setup. The agent knows it from the chat, and the server drops a write of a
    ///     value that the agent knows, so only the phone can put it into the setup.
    ///   - pendingStart: The start that the app kept on disk, if one has an open result.
    public init(
        conversationID: String, connection: any RunSetupConnection, writer: String,
        store: RunSetupStore, pick: RunSetupPick? = nil, pendingStart: RunSetupPendingStart? = nil,
        pace: RunSetupPace = .live, newKey: @escaping () -> String = { UUID().uuidString }
    ) {
        self.conversationID = conversationID
        client = RunSetupClient(connection: connection)
        self.writer = writer
        self.store = store
        self.pick = pick
        self.pace = pace
        self.newKey = newKey
        key = newKey()
        if let pendingStart, pendingStart.conversationID == conversationID {
            state.pendingStart = pendingStart
            state.limitCents = pendingStart.limitCents
            state.notice = .startUnconfirmed
        }
    }

    public func open() {
        guard leaseTask == nil, state.startedRunID == nil else { return }
        epoch += 1
        state.isStale = true
        leaseTask = Task { [epoch] in await self.follow(epoch) }
    }

    /// The server has no call that ends a lease, so the lease ends by itself 30 seconds later.
    public func close() {
        epoch += 1
        loadNumber += 1
        leaseTask?.cancel()
        leaseTask = nil
        state.lease = .unknown
        state.isStale = true
    }

    /// Pull to refresh, and the retry of a failed load.
    public func refresh() async {
        guard state.busy == nil, state.pendingStart == nil, state.startedRunID == nil else { return }
        await load()
    }

    /// The person added, tested or deleted a key. Only the server knows which payments work now.
    public func keysChanged() async {
        await refresh()
        await loadOptions()
    }

    public func dismissNotice() {
        guard state.pendingStart == nil else { return }
        state.notice = nil
    }

    // MARK: What the person can change

    public func loadOptions() async {
        optionsNumber += 1
        let number = optionsNumber
        state.optionsProblem = nil
        do {
            let options = try await client.options()
            if number == optionsNumber { state.options = options }
        } catch {
            if number == optionsNumber { state.optionsProblem = RunSetupProblem(RunSetupFailure(error)) }
        }
    }

    public func setLimit(cents: Int?) {
        guard state.canChange, let review = state.review else { return }
        state.limitCents = cents.flatMap { $0 > 0 ? $0 : nil }
        choose { $0.limit = .init(cents: state.limitCents, inSetup: review.limitCents) }
    }

    public func setPayment(_ payment: RunSetupPayment, role: String) {
        guard state.canChange, let model = state.review?.models.first(where: { $0.role == role }),
            model.choices.contains(payment)
        else { return }
        choose { $0.choose(payment, role: role, name: model.name, inSetup: model.payment) }
        state.payments[role] = payment
    }

    public func setEngine(_ engine: RunSetupEngine) async {
        guard engine.isAvailable, engine.id != state.review?.engine else { return }
        await change(.engine(engine.id))
    }

    /// Sets the main model of the run, with the one who pays for it.
    public func setModel(_ model: RunSetupModelChoice) async {
        await change(.model(name: model.name, payment: model.payment))
    }

    /// Only an act of the person comes here: a late answer must not write after the sign-out.
    private func choose(_ edit: (inout RunSetupChoices) -> Void) {
        var choices = store.choices(conversationID)
        edit(&choices)
        store.keepChoices(choices, conversationID: conversationID)
    }

    private func change(_ edit: RunSetupDraftEdit) async {
        guard state.canChange, let review = state.review else { return }
        // Before the request goes out: the setup can have the new model although no answer arrives.
        if case .model(let name, let payment) = edit {
            choose { $0.choose(payment, role: RunSetupContract.mainRole, name: name, inSetup: payment) }
        }
        state.busy = .change
        state.notice = nil
        let notice: Notice?
        do {
            let isSaved = try await client.edit(
                edit, in: conversationID, revision: review.revision, writer: writer)
            notice = isSaved ? nil : .setupChanged
        } catch {
            let failure = RunSetupFailure(error)
            notice = failure.leavesResultOpen ? .changeUnconfirmed : .problem(note(failure))
        }
        state.busy = nil
        state.notice = notice
        state.isStale = true
        if leaseTask != nil { await load() }
    }

    // MARK: Start

    /// Starts the run, or sends a start with an open result again. A second slide while the first one
    /// is on its way does nothing.
    public func start() async {
        guard state.canStart, await isStartAllowed() else { return }
        let isRepeat = state.pendingStart != nil
        let start: RunSetupPendingStart
        if let pending = state.pendingStart {
            start = pending
        } else {
            guard let review = state.review, let limit = state.limitCents else { return }
            start = RunSetupPendingStart(
                key: key, conversationID: conversationID, writer: writer, revision: review.revision,
                limitCents: limit,
                payments: review.models.compactMap { model in
                    state.payments[model.role].map { .init(role: model.role, name: model.name, payment: $0) }
                },
                secretIDs: review.savedSecretIDs)
            // The server can refuse this start after the screen or the app closed. The next review then shows
            // what the person saw here, not a newer proposal.
            choose { choices in
                choices.limit = .init(cents: limit, inSetup: review.limitCents)
                for model in review.models {
                    guard let payment = state.payments[model.role] else { continue }
                    choices.choose(payment, role: model.role, name: model.name, inSetup: model.payment)
                }
            }
        }
        state.busy = .start
        state.notice = nil
        state.pendingStart = start
        do {
            // The key stays the same: the server refuses for the consent before it looks at the start.
            let runID = try await repeatAfterConsent(requireConsent) { try await client.submit(start) }
            guard let runID else {
                // The person can have closed the screen, so the start must end as each other refused one.
                throw RunSetupFailure.refused(status: 403, code: RunSetupContract.consent)
            }
            state.pendingStart = nil
            state.busy = nil
            state.startedRunID = runID
            close()
            onStarted?(runID)
        } catch {
            state.busy = nil
            let failure = RunSetupFailure(error)
            guard !isOpen(failure, isRepeat: isRepeat) else {
                state.isOffline = failure == .unreachable
                state.notice = .startUnconfirmed
                return
            }
            // The server refused, so there is no run. The next start is a new one.
            state.pendingStart = nil
            state.isStale = true
            let problem = note(failure)
            state.notice = problem == .setupChanged ? .setupChanged : .problem(problem)
            onReviewAgain?()
            if leaseTask != nil { await load() }
        }
    }

    /// Asks before anything of the start changes. A start that the person did not see must not go out, so a setup
    /// that changed during the question needs a new slide.
    private func isStartAllowed() async -> Bool {
        guard let requireConsent else { return true }
        let (review, limit, payments) = (state.review, state.limitCents, state.payments)
        state.isAsking = true
        let isAllowed = await requireConsent(false)
        state.isAsking = false
        guard isAllowed else { return false }
        // An open start goes out as it was, whatever the review shows.
        if state.pendingStart != nil { return state.canStart }
        guard (state.review, state.limitCents, state.payments) == (review, limit, payments) else {
            state.notice = .setupChanged
            return false
        }
        return state.canStart
    }

    /// Whether a run can exist after this answer.
    private func isOpen(_ failure: RunSetupFailure, isRepeat: Bool) -> Bool {
        guard !failure.leavesResultOpen, case .refused(let status, let code) = failure else { return true }
        if let code, RunSetupContract.working.contains(code) { return true }
        // The server gives these before it looks for the key, so they say nothing about an earlier send.
        return isRepeat && [401, 403, 429].contains(status)
    }

    // MARK: Loading

    private func follow(_ epoch: Int) async {
        while epoch == self.epoch {
            let hadStart = state.pendingStart != nil
            do {
                let lease = try await client.lease(conversationID, writer: writer)
                guard epoch == self.epoch else { return }
                state.isOffline = false
                let isNew = lease == .held && state.lease != .held
                // The server holds the setup itself while it checks a start of this phone.
                if lease == .held || !(hadStart || state.pendingStart != nil) { state.lease = lease }
                // While another client held the lease, it can have changed the setup.
                if state.busy == nil, state.pendingStart == nil, isNew || state.isStale { await load() }
            } catch {
                guard epoch == self.epoch else { return }
                let failure = RunSetupFailure(error)
                // With no answer the lease can end, and another client can take it.
                state.lease = .unknown
                if failure == .unreachable { state.isOffline = true }
                if failure.isNotFound, state.pendingStart == nil {
                    showNoSetup()
                } else if state.review == nil {
                    state.phase = .failed(note(failure))
                }
            }
            guard epoch == self.epoch else { return }
            // A lease lasts 30 seconds. Two renewals can fail before it ends.
            do { try await pace.sleep(state.lease == .held ? 10 : 5) } catch { return }
        }
    }

    private func load() async {
        loadNumber += 1
        let number = loadNumber
        state.isStale = true
        async let balance = try? client.balanceCents()
        do {
            var review = try await client.review(conversationID)
            if let pick, review.repository == nil, state.lease == .held, number == loadNumber,
                (try? await client.edit(
                    .repository(pick), in: conversationID, revision: review.revision, writer: writer)) == true
            {
                review = try await client.review(conversationID)
            }
            let balanceCents = await balance
            // A start that went out during the load keeps the review that it was made from.
            guard number == loadNumber, state.pendingStart == nil, state.startedRunID == nil else { return }
            show(review, balanceCents: balanceCents ?? nil)
        } catch {
            guard number == loadNumber else { return }
            let failure = RunSetupFailure(error)
            if failure == .unreachable { state.isOffline = true }
            if failure.isNotFound {
                state.review = nil
                showNoSetup()
                onReviewAgain?()
            } else if state.review == nil {
                state.phase = .failed(note(failure))
            }
        }
    }

    private func showNoSetup() {
        state.phase = .noSetup
        // A new setup in this chat is another run. The old payer and limit do not apply to it.
        store.endSetup(conversationID)
    }

    private func show(_ review: RunSetupReview, balanceCents: Int?) {
        let old = state.review
        state.review = review
        state.balanceCents = balanceCents
        state.phase = .ready
        state.isStale = false
        let choices = store.choices(conversationID)
        state.limitCents = choices.limitCents(inSetup: review.limitCents).flatMap { $0 > 0 ? $0 : nil }
        state.payments = [:]
        // The person's choice stays, also when its key stopped to work. It never becomes credit here.
        for model in review.models { state.payments[model.role] = choices.payment(for: model) }
        key = newKey()
        if let old, old.revision != review.revision { onReviewAgain?() }
        if review.repositoryProblem == .gitHubNeeded { onNeedsGitHub?() }
    }

    private func note(_ failure: RunSetupFailure) -> RunSetupProblem {
        let problem = RunSetupProblem(failure)
        if problem == .openOnAnotherDevice { state.lease = .otherDevice }
        if problem == .gitHubNeeded { onNeedsGitHub?() }
        return problem
    }
}
