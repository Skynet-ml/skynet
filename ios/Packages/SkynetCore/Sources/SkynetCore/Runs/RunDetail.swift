import Foundation

/// The spending limit of a run, in cents. The app shows it and never changes it.
public struct RunBudget: Sendable, Equatable {
    public let limitCents: Decimal
    /// Settled spend that counts against the limit.
    public let spentCents: Decimal
    /// Money held for work that still runs.
    public let reservedCents: Decimal
    public let isUncapped: Bool
    /// False while only the setup uses the budget; the holds are then not the run's.
    private let hasRun: Bool

    init?(_ json: RunJSON) {
        guard json.isObject, let limit = json["total_cents"].decimal else { return nil }
        limitCents = limit
        spentCents = json["run_spent_cents"].decimal ?? 0
        reservedCents = json["reserved_cents"].decimal ?? 0
        isUncapped = json["uncapped"].bool ?? false
        hasRun = json["job_id"].string != nil
    }

    /// What the budget bar shows, the same as on the web.
    public var usedCents: Decimal { hasRun ? spentCents + reservedCents : spentCents }

    /// The filled part of the budget bar, from 0 to 1. `nil` when the run has no limit.
    public var usedShare: Double? {
        guard !isUncapped, limitCents > 0 else { return nil }
        return min(1, max(0, NSDecimalNumber(decimal: usedCents / limitCents).doubleValue))
    }

    var isUsedUp: Bool { !isUncapped && limitCents <= spentCents + reservedCents }
}

/// The part of a run that both the detail route and the status stream send.
struct RunLive: Sendable, Equatable {
    var status: RunStatus
    var stopReason: String?
    var hasEvaluatedResult: Bool
    /// More detail than `stopReason` about a run that stopped at its limit.
    var stopCause: String?
    var isRecovering: Bool
    var wasInterrupted: Bool
    var budget: RunBudget?
    var projectedCents: Decimal?

    init?(_ json: RunJSON) {
        guard let status = json["status"].string else { return nil }
        self.status = RunStatus(status)
        stopReason = json["stop_reason"].string
        hasEvaluatedResult = json["result_availability"].string == "evaluated"
        stopCause = json["terminal_evidence"]["stop_cause"].string
        isRecovering = json["recovery"]["state"].string == "recovering"
        wasInterrupted = json["recovery"]["state"].string == "interrupted" || stopReason == "interrupted"
        budget = RunBudget(json["execution_budget"])
        projectedCents = json["terminal_evidence"]["budget_projection"]["projected_cents"].decimal
    }

    /// The server refuses to resume below these amounts, and the phone cannot raise the limit.
    var limitBlocksResume: Bool {
        if status == .stopped, stopReason == "budget_reached" { return budget?.isUsedUp ?? true }
        if status == .paused, stopReason == "budget_projected", let budget, let projectedCents {
            return budget.limitCents <= projectedCents
        }
        return false
    }
}

/// One tick of the status stream.
struct RunTick: Sendable, Equatable {
    let live: RunLive
    let logCount: Int
    let progressCount: Int

    init?(_ json: RunJSON) {
        guard let live = RunLive(json) else { return nil }
        self.live = live
        logCount = json["log_count"].int ?? 0
        progressCount = json["progress_count"].int ?? 0
    }
}

/// One point of the score chart. `number` counts versions from 1; the start is version 1.
public struct RunScorePoint: Sendable, Equatable, Identifiable {
    public let number: Int
    public let score: Double
    /// The best score up to this version.
    public let best: Double
    public var id: Int { number }
}

/// One progress row. The rows keep their count and order, because the delta cursor is a position.
struct RunProgressRow: Sendable, Equatable {
    struct Candidate: Sendable, Equatable {
        let id: String
        let score: Double
        let lane: Int
    }

    let candidate: Candidate?
    let minimizes: Bool

    init(_ json: RunJSON) {
        let metrics = json["metrics"]
        minimizes = metrics["direction"].string == "minimize"
        guard json["event"].string == "candidate", let id = metrics["candidate_id"].string,
            let score = metrics["score"].double
        else {
            candidate = nil
            return
        }
        candidate = Candidate(id: id, score: score, lane: max(0, metrics["lane_index"].int ?? 0))
    }

    /// The chart of the newest engine lane. Candidate ids start at "0" again in each lane.
    static func points(_ rows: [RunProgressRow], minimizes: Bool) -> [RunScorePoint] {
        let candidates = rows.compactMap(\.candidate)
        let lane = candidates.map(\.lane).max() ?? 0
        var seen: Set<String> = []
        let scored = candidates.filter { $0.lane == lane && seen.insert($0.id).inserted }
            .enumerated()
            .map { (number: (Int($0.element.id) ?? $0.offset) + 1, score: $0.element.score) }
            .sorted { $0.number < $1.number }
        var best = minimizes ? Double.infinity : -Double.infinity
        return scored.map { point in
            best = minimizes ? min(best, point.score) : max(best, point.score)
            return RunScorePoint(number: point.number, score: point.score, best: best)
        }
    }
}

/// The best version of a run.
public enum RunBest: Sendable, Equatable {
    /// The run has no result, or it ended before it chose one.
    case none
    /// The run ended and the starting point stayed the best.
    case startingPoint
    /// Changes to the repository.
    case changes([RunFileChange])
    /// An old run that optimized a text, not a repository.
    case text(String)
}

public enum RunPullRequest: Sendable, Equatable {
    case open(url: URL, number: Int)
    /// The run pushed a branch; the page can open the pull request.
    case branch(url: URL, name: String)
    case failed

    init?(_ json: RunJSON) {
        guard json.isObject else { return nil }
        // Only a web address can go to the browser.
        let url = json["url"].string.flatMap { URL(string: $0) }
            .flatMap { $0.scheme?.lowercased() == "https" && $0.host != nil ? $0 : nil }
        if let url, let number = json["number"].int {
            self = .open(url: url, number: number)
        } else if json["error"].string != nil {
            self = .failed
        } else if let url, let name = json["branch"].string, !name.isEmpty {
            self = .branch(url: url, name: name)
        } else {
            return nil
        }
    }
}

struct RunResult: Sendable, Equatable {
    let start: Double?
    let now: Double?
    let improvement: Double?
    let minimizes: Bool
    let best: RunBest
    let pullRequest: RunPullRequest?

    init?(_ json: RunJSON) {
        guard json.isObject else { return nil }
        start = json["baseline_score"].double
        now = json["best_score"].double
        improvement = json["metric_improvement"].double
        minimizes = json["direction"].string == "minimize"
        pullRequest = RunPullRequest(json["details"]["pull_request"])
        let candidate = json["best_candidate"]
        let text =
            candidate.string
            ?? candidate.object.sorted { $0.key < $1.key }
            .map { "## \($0.key)\n\($0.value.string ?? "")" }.joined(separator: "\n\n")
        let changes = RunPatch.parse(text)
        if !changes.isEmpty {
            best = .changes(changes)
        } else if text.allSatisfy(\.isWhitespace) {
            best = json["best_candidate"].isPresent ? .startingPoint : .none
        } else {
            best = .text(text)
        }
    }
}

/// One answer of the detail route. `progress` and `log` can be the newest part only.
struct RunDetailAnswer: Sendable {
    let run: RunDetail
    let progress: [RunProgressRow]
    let progressOffset: Int
    let log: [RunLogLine]
    /// How many log rows the server had, for the next delta request.
    let logCount: Int
    let isWholeLog: Bool

    init(_ json: RunJSON) throws(RunFailure) {
        guard let run = RunDetail(json) else { throw .unreadable }
        self.run = run
        progress = json["progress_events"].array.map { RunProgressRow($0) }
        progressOffset = json["progress_offset"].int ?? 0
        let rows = json["logs"].array
        let offset = json["logs_offset"].int ?? 0
        log = rows.compactMap { RunLogLine($0) }
        logCount = offset + rows.count
        isWholeLog = offset == 0
    }
}

/// One run, as its page shows it.
public struct RunDetail: Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String?
    public let createdAt: Date?
    public let startedAt: Date?
    public let completedAt: Date?
    public let elapsedSeconds: Double?
    var live: RunLive
    var progress: [RunProgressRow] = [] {
        didSet { updateScores() }
    }
    let username: String?
    let role: String?
    private let pausable: Bool
    private let resumable: Bool
    private let result: RunResult?
    public private(set) var points: [RunScorePoint] = []
    /// `nil` until the first version has a score.
    public private(set) var scores: RunScores?

    init?(_ json: RunJSON) {
        guard let id = json["optimization_id"].string, let live = RunLive(json) else { return nil }
        self.id = id
        self.live = live
        name = json["name"].string
        createdAt = json["created_at"].date
        startedAt = json["started_at"].date
        completedAt = json["completed_at"].date
        elapsedSeconds = json["elapsed_seconds"].double
        username = json["username"].string
        role = json["effective_role"].string
        pausable = json["pausable"].bool ?? false
        resumable = json["resumable"].bool ?? false
        result = RunResult(json["blackbox_result"])
        updateScores()
    }

    public var status: RunStatus { live.status }
    public var budget: RunBudget? { live.budget }
    public var pullRequest: RunPullRequest? { result?.pullRequest }

    /// The result of a run that stopped at its limit counts only when the server finished its evaluation.
    public var best: RunBest {
        if live.status == .stopped, !live.hasEvaluatedResult { return .none }
        return result?.best ?? .none
    }

    var needsPauseCheck: Bool { live.status == .running && !pausable }

    var controls: Set<RunControl> {
        RunControl.allowed(
            status: live.status, pausable: pausable, resumable: resumable, limitBlocksResume: live.limitBlocksResume)
    }

    private mutating func updateScores() {
        let minimizes = result?.minimizes ?? false || progress.contains(where: \.minimizes)
        points = RunProgressRow.points(progress, minimizes: minimizes)
        let start = result?.start ?? points.first?.score
        let now = result?.now ?? points.last?.best
        guard start != nil || now != nil else {
            scores = nil
            return
        }
        var improvement = result?.improvement
        if improvement == nil, let start, let now { improvement = minimizes ? start - now : now - start }
        scores = RunScores(start: start, now: now, improvement: improvement, lowerIsBetter: minimizes)
    }
}

/// One candidate with its calls and cost so far.
public struct RunCandidate: Sendable, Equatable, Identifiable {
    public enum State: Sendable, Equatable {
        case running, done, failed
        case unknown(String)
    }

    public let id: String
    public let role: String?
    public let state: State
    public let callCount: Int
    public let costUSD: Double
    public let startedAt: Date?

    init?(_ json: RunJSON) {
        guard let id = json["candidate_id"].string else { return nil }
        self.id = id
        role = json["role"].string.flatMap { $0.isEmpty ? nil : $0 }
        state =
            switch json["state"].string ?? "" {
            case "running": .running
            case "done": .done
            case "failed": .failed
            case let other: .unknown(other)
            }
        callCount = json["call_count"].int ?? 0
        costUSD = json["cost_usd"].double ?? 0
        startedAt = json["started_at"].date
    }
}
