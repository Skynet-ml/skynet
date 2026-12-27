import Foundation

// Which text of the app's catalog says what a run does. The view reads the text. The server's own
// text stays out: it is English only, and it can name prices.

private let prefix = "mobile.runs."

extension RunStatus {
    /// The groups of the list, in their order on the screen.
    public enum Group: String, Sendable, CaseIterable, Identifiable {
        case active, paused, ended
        public var id: Self { self }

        public var textKey: String { self == .paused ? RunStatus.paused.textKey : "\(prefix)group.\(rawValue)" }
    }

    public var textKey: String {
        if case .unknown = self { return "\(prefix)status.unknown" }
        return "\(prefix)status.\(rawValue)"
    }

    /// A state that this app version does not know goes with the active runs, where the person sees it.
    public var group: Group {
        if self == .paused { return .paused }
        return isFinal ? .ended : .active
    }
}

extension RunControl {
    /// The order on the screen: the control that a person can take back comes first.
    public static func inOrder(_ controls: Set<RunControl>) -> [RunControl] { allCases.filter(controls.contains) }

    public var titleKey: String { "\(prefix)control.\(rawValue)" }
    public var questionKey: String { "\(prefix)confirm.\(rawValue).title" }
    public var explanationKey: String { "\(prefix)confirm.\(rawValue).body" }
}

extension RunControlProblem {
    public var textKey: String {
        switch self {
        case .stateChanged: "\(prefix)problem.changed"
        case .notPausableYet: "\(prefix)problem.not_yet"
        case .notResumable: "\(prefix)problem.no_point"
        case .attemptsUsedUp: "\(prefix)problem.attempts"
        case .limitTooLow: "\(prefix)problem.limit"
        case .balanceEmpty: "\(prefix)problem.balance"
        case .money(let notice): notice.rawValue
        case .unconfirmed: "\(prefix)problem.unconfirmed"
        case .notAllowed: "errors.forbidden"
        case .notFound: "errors.not_found"
        case .other(let status): RunFailure.refused(status: status, code: nil).textKey
        }
    }
}

extension RunFailure {
    public var textKey: String {
        switch self {
        case .unreachable: "errors.network"
        case .unreadable: "errors.generic"
        case .refused(let status, _):
            switch status {
            case 401: "errors.session_expired"
            case 403: "errors.forbidden"
            case 404: "errors.not_found"
            case 429: "errors.rate_limit"
            case 500...: "errors.server"
            default: "errors.generic"
            }
        }
    }
}

extension RunFailure {
    /// The server does not open the route to the app, so another try gives the same answer.
    public var canRetry: Bool {
        if case .refused(403, _) = self { return false }
        return true
    }

    public var fileListTextKey: String { canRetry ? textKey : "\(prefix)files.closed" }
    public var fileTextKey: String { canRetry ? textKey : "\(prefix)file.closed" }
}

extension RunFileContent {
    /// The text that takes the place of the file; `nil` when the file shows.
    public var textKey: String? {
        switch self {
        case .text(let text): text.isEmpty ? "\(prefix)file.empty" : nil
        case .binary: "mobile.content.diff.binary"
        case .tooLarge: "\(prefix)file.too_large"
        case .missing: "\(prefix)file.missing"
        case .changeDoesNotFit: "\(prefix)file.no_fit"
        }
    }
}

/// Why a run stands still or ended early.
///
/// The server has a stable value for a limit, a network stop and an interruption. For each other error
/// it has only a raw text, so the person learns how far the run came and where to look.
public enum RunReason: String, Sendable, CaseIterable {
    case recovering
    case limitReached = "limit"
    case balanceEmpty = "balance"
    case beforeLimit = "limit_ahead"
    case networkLimit = "network"
    case networkUnknown = "network_unknown"
    case interrupted
    case failedEarly = "failed_early"
    case failed

    public enum Tone: Sendable {
        case info, warning, error
    }

    public var textKey: String { "\(prefix)reason.\(rawValue)" }

    public var tone: Tone {
        switch self {
        case .recovering: .info
        case .limitReached, .balanceEmpty, .beforeLimit, .networkLimit, .networkUnknown: .warning
        case .interrupted, .failedEarly, .failed: .error
        }
    }
}

extension RunDetail {
    public var reason: RunReason? {
        switch live.status {
        case .failed:
            if live.wasInterrupted { return .interrupted }
            return points.isEmpty ? .failedEarly : .failed
        case .stopped where live.stopReason == "budget_reached":
            switch live.stopCause {
            case "sandbox_traffic": return .networkLimit
            case "sandbox_traffic_unmeasured": return .networkUnknown
            // A run with no limit of its own stops only when the account has nothing left.
            default: return live.budget?.isUncapped == true ? .balanceEmpty : .limitReached
            }
        case .paused where live.stopReason == "budget_projected": return .beforeLimit
        case .success, .cancelled, .stopped: return nil
        default: return live.isRecovering ? .recovering : nil
        }
    }

    /// The text for a run with no changes to show; `nil` when it has some.
    public var bestTextKey: String? {
        switch best {
        case .none: status.isFinal ? "\(prefix)best.none" : "\(prefix)best.not_yet"
        case .startingPoint: "\(prefix)best.start"
        case .changes, .text: nil
        }
    }

    /// The time that the run worked. A run that still works goes on after the last load.
    public func workSeconds(loadedAt: Date, now: Date) -> Double? {
        guard let elapsedSeconds else { return nil }
        let isWorking = startedAt != nil && live.status.isActive
        return elapsedSeconds + (isWorking ? max(0, now.timeIntervalSince(loadedAt)) : 0)
    }
}

extension RunFileChange.Kind {
    public var textKey: String {
        switch self {
        case .added: "\(prefix)file.added"
        case .deleted: "\(prefix)file.deleted"
        case .modified: "\(prefix)file.changed"
        case .renamed: "\(prefix)file.renamed"
        }
    }
}

extension RunUsage.Group {
    /// The text for a cost with no model, or for a model that the server does not name.
    /// `nil` for a model: its id is its name.
    public var textKey: String? {
        if isModelWork { return key == nil ? "\(prefix)usage.other" : nil }
        return ["sandbox", "setup", "rounding"].contains(key) ? "\(prefix)usage.\(key!)" : "\(prefix)usage.other"
    }
}

extension RunDetailModel.LogPhase {
    public var textKey: String? {
        switch self {
        case .idle: nil
        case .live: "\(prefix)log.live"
        case .reconnecting: "\(prefix)log.reconnecting"
        case .ended: "\(prefix)log.ended"
        }
    }
}

extension RunDetailModel.State {
    /// Why the content is not up to date. It is `nil` with no network, because the shell's banner says that.
    public var staleTextKey: String? { hasNetwork ? failure?.textKey : nil }
}

extension RunListModel.State {
    /// Why the runs are not up to date. It is `nil` with no network, because the shell's banner says that,
    /// and before the first runs, because the failure then takes their place.
    public var staleTextKey: String? { hasNetwork && phase == .ready ? failure?.textKey : nil }

    /// What the list shows below its search and filter.
    public enum Content: Sendable, Equatable {
        case loading
        case failed(RunFailure)
        /// The person has no runs.
        case noRuns
        /// The filter or the search hides all runs.
        case noMatch
        case runs([Section])
    }

    public struct Section: Sendable, Equatable, Identifiable {
        public let group: RunStatus.Group
        public let runs: [RunSummary]
        public var id: RunStatus.Group { group }
    }

    public var content: Content {
        let runs = runs
        guard runs.isEmpty else {
            return .runs(
                RunStatus.Group.allCases.compactMap { group in
                    let members = runs.filter { $0.status.group == group }
                    return members.isEmpty ? nil : Section(group: group, runs: members)
                })
        }
        switch phase {
        case .failed(let failure): return .failed(failure)
        case .ready where hasAllRuns:
            return filter == nil && loadedCount == 0 ? .noRuns : .noMatch
        case .ready where !isLoading: return .noMatch
        default: return .loading
        }
    }
}

/// Text that stays left to right inside right-to-left text, such as a path or a model id.
public func leftToRight(_ text: String) -> String { "\u{2066}\(text)\u{2069}" }
