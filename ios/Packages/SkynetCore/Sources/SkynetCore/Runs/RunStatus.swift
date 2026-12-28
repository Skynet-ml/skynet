import Foundation

/// A run state. A state that this app version does not know stays readable as `unknown`.
public enum RunStatus: Sendable, Hashable {
    case pending, validating, running, success, failed, cancelled, paused, stopped
    case unknown(String)

    /// The states that the server accepts as a list filter.
    public static let known: [RunStatus] = [
        .pending, .validating, .running, .paused, .success, .stopped, .failed, .cancelled,
    ]

    public init(_ rawValue: String) {
        self = Self.known.first { $0.rawValue == rawValue } ?? .unknown(rawValue)
    }

    public var rawValue: String {
        switch self {
        case .pending: "pending"
        case .validating: "validating"
        case .running: "running"
        case .success: "success"
        case .failed: "failed"
        case .cancelled: "cancelled"
        case .paused: "paused"
        case .stopped: "stopped"
        case .unknown(let value): value
        }
    }

    /// A worker has the run, or will take it.
    public var isActive: Bool {
        self == .pending || self == .validating || self == .running
    }

    /// The status stream of the run ends here. A paused run is not final: it can resume, also from the web.
    public var isFinal: Bool {
        self == .success || self == .failed || self == .cancelled || self == .stopped
    }

    /// The log stream of the run ends here. An unknown state counts as open, because the server closes the stream.
    var endsLog: Bool { isFinal || self == .paused }
}

public enum RunControl: String, Sendable, Hashable, CaseIterable {
    case pause, resume, cancel

    /// The controls that the server accepts for a run in this state.
    ///
    /// `pausable` and `resumable` are the server's own checks (a saved checkpoint, attempts left).
    static func allowed(
        status: RunStatus, pausable: Bool, resumable: Bool, limitBlocksResume: Bool
    ) -> Set<RunControl> {
        var controls: Set<RunControl> = []
        if status.isActive || status == .paused { controls.insert(.cancel) }
        if status == .running, pausable { controls.insert(.pause) }
        if resumable, status == .paused || status.isFinal, status != .success, !limitBlocksResume {
            controls.insert(.resume)
        }
        return controls
    }
}

/// Why a control did not take effect. The view maps each case to its own text.
public enum RunControlProblem: Sendable, Equatable {
    /// The run is in another state than the person saw.
    case stateChanged
    /// The run has no saved checkpoint yet; a later try can work.
    case notPausableYet
    /// The run has no point to resume from.
    case notResumable
    case attemptsUsedUp
    /// The run needs a higher spending limit, which the phone cannot set.
    case limitTooLow
    case balanceEmpty
    /// Another money error. The app states the same facts as in its other tabs.
    case money(MoneyNotice)
    case notAllowed
    case notFound
    /// No answer arrived, so the control may have worked. Only the reloaded state tells.
    case unconfirmed
    case other(status: Int)

    init(_ failure: RunFailure) {
        guard case .refused(let status, let code) = failure else {
            self = .unconfirmed
            return
        }
        self =
            switch code {
            case "optimization.already_terminal", "optimization.cancel_conflict", "optimization.pause_wrong_status",
                "optimization.resume_wrong_status":
                .stateChanged
            case "optimization.pause_not_pausable": .notPausableYet
            case "optimization.resume_not_resumable", "optimization.resume_target_retired": .notResumable
            case "optimization.resume_exhausted": .attemptsUsedUp
            case "optimization.resume_budget_projected": .limitTooLow
            case "billing.insufficient_funds": .balanceEmpty
            default:
                if let notice = MoneyNotice(code: code, status: status) {
                    .money(notice)
                } else {
                    switch status {
                    case 403: .notAllowed
                    case 404: .notFound
                    case 409: .stateChanged
                    default: .other(status: status)
                    }
                }
            }
    }
}
