import Foundation

/// The starts that the person must know about after the setup screen closed. A start goes on without its screen.
@MainActor
public final class RunSetupStarts {
    public enum Status: Sendable, Equatable {
        /// The request is on its way.
        case sending
        /// No answer came, so the run may exist. Also from an earlier launch of the app.
        case noAnswer
        case started(runID: String)
        case refused(RunSetupProblem)
        /// The agent worked on a setup, but no run started from it.
        case unfinished
    }

    public struct Start: Sendable, Equatable {
        public let conversationID: String
        public let status: Status
    }

    /// The start to show, if there is one.
    public private(set) var shown: Start? {
        didSet { if shown != oldValue { onChange?(shown) } }
    }
    public var onChange: ((Start?) -> Void)?

    public let store: RunSetupStore
    /// What this launch of the app knows. The store knows only which starts have no answer.
    private var known: [String: Status] = [:]

    public init(store: RunSetupStore) {
        self.store = store
        update()
    }

    /// Follows the review of one chat, from its first state on.
    func follow(_ review: RunSetupReviewModel) -> (RunSetupReviewModel.State) -> Void {
        let id = review.conversationID
        var last = review.state
        return { [self] state in
            defer { last = state }
            // The start is on the disk before the request goes out. Only a change is written: a late answer
            // must not bring back a value that the sign-out removed.
            if state.pendingStart != last.pendingStart { store.keep(state.pendingStart, conversationID: id) }
            guard state.pendingStart != last.pendingStart || state.busy != last.busy
                || state.startedRunID != last.startedRunID || state.notice != last.notice
            else { return }
            if let runID = state.startedRunID {
                known[id] = .started(runID: runID)
                store.endSetup(id)
            } else if state.busy == .start {
                known[id] = .sending
            } else if state.pendingStart != nil {
                known[id] = .noAnswer
            } else if known[id] == .sending || known[id] == .noAnswer {
                switch state.notice {
                case .setupChanged: known[id] = .refused(.setupChanged)
                case .problem(let problem): known[id] = .refused(problem)
                // The reason follows in the next change.
                default: return
                }
            }
            update()
        }
    }

    /// The person saw on the screen what ended there.
    public func screenClosed() { forgetEnded() }

    /// The person read the message or acted on it.
    public func dismiss() {
        if shown?.status == .unfinished { store.openSetup = nil }
        forgetEnded()
    }

    /// The chat has a new setup, so the revision of an older start is gone: it can only have made the run that the
    /// person copied. Without this, the copy would open at the older start.
    public func copied(into conversationID: String) {
        guard known[conversationID] != .sending else { return }
        known[conversationID] = nil
        store.keep(nil, conversationID: conversationID)
        store.endSetup(conversationID)
        update()
    }

    private func forgetEnded() {
        known = known.filter { $0.value == .sending || $0.value == .noAnswer }
        update()
    }

    private func update() {
        var all = known
        for id in store.pendingStarts.keys where all[id] == nil { all[id] = .noAnswer }
        if all.isEmpty, let id = store.openSetup?.conversationID { all[id] = .unfinished }
        // News first, then the start that needs the person.
        func rank(_ status: Status) -> Int {
            switch status {
            case .started: 0
            case .refused: 1
            case .noAnswer: 2
            case .sending: 3
            case .unfinished: 4
            }
        }
        shown = all.min { (rank($0.value), $0.key) < (rank($1.value), $1.key) }
            .map { Start(conversationID: $0.key, status: $0.value) }
    }
}

extension RunSetupReviewModel {
    /// Keeps the start of this review for the time after its screen. The view gets each state after that.
    public func follow(by starts: RunSetupStarts, _ onState: @escaping (State) -> Void) {
        let note = starts.follow(self)
        onChange = { state in
            note(state)
            onState(state)
        }
    }
}

extension RunSetupStarts.Status {
    public var text: RunSetupText {
        switch self {
        case .sending: RunSetupText("start.working")
        case .noAnswer: RunSetupText("pending.text")
        case .started: RunSetupText("start.done")
        case .refused(let problem): problem.text
        case .unfinished: RunSetupText("unfinished.text")
        }
    }
}
