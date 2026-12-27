import Foundation

/// The start and present score of a run.
public struct RunScores: Sendable, Equatable {
    public let start: Double?
    public let now: Double?
    /// Positive when the run got better, also when a lower score is better.
    public let improvement: Double?
    public let lowerIsBetter: Bool

    init(start: Double?, now: Double?, improvement: Double?, lowerIsBetter: Bool) {
        self.start = start
        self.now = now
        self.improvement = improvement
        self.lowerIsBetter = lowerIsBetter
    }
}

/// One row of the run list.
public struct RunSummary: Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String?
    public internal(set) var status: RunStatus
    public let createdAt: Date?
    public let startedAt: Date?
    public let completedAt: Date?
    public let elapsedSeconds: Double?
    /// `nil` until the run has a result.
    public let scores: RunScores?
    let username: String?
    let role: String?
    let pausable: Bool
    let resumable: Bool

    init?(_ json: RunJSON) {
        guard let id = json["optimization_id"].string else { return nil }
        self.id = id
        name = json["name"].string
        status = RunStatus(json["status"].string ?? "")
        createdAt = json["created_at"].date
        startedAt = json["started_at"].date
        completedAt = json["completed_at"].date
        elapsedSeconds = json["elapsed_seconds"].double
        let start = json["baseline_test_metric"].double
        let now = json["optimized_test_metric"].double
        let improvement = json["metric_improvement"].double
        if start == nil, now == nil {
            scores = nil
        } else {
            // A list row has no direction, so a gain against the raw change marks a run that minimizes.
            let change = (now ?? 0) - (start ?? 0)
            let minimizes = improvement.map { $0 * change < 0 } ?? false
            scores = RunScores(start: start, now: now, improvement: improvement, lowerIsBetter: minimizes)
        }
        username = json["username"].string
        role = json["role"].string
        pausable = json["pausable"].bool ?? false
        resumable = json["resumable"].bool ?? false
    }

    /// The controls that the server allows. A list row has no budget, so a run that stopped at its
    /// limit offers Resume only on its own page.
    public var controls: Set<RunControl> {
        RunControl.allowed(
            status: status, pausable: pausable, resumable: resumable, limitBlocksResume: status == .stopped)
    }

    func matches(_ search: String) -> Bool {
        (name ?? id).range(of: search, options: [.caseInsensitive, .diacriticInsensitive]) != nil
    }
}

/// Whether a run is the person's own. The server marks a shared run with the person's share role.
/// An administrator reads every run with no role, so the owner's name decides too.
func isOwnRun(username: String?, role: String?, me: String) -> Bool {
    func normal(_ name: String) -> String { name.trimmingCharacters(in: .whitespaces).lowercased() }
    return role == nil && (username.map { normal($0) == normal(me) } ?? true)
}

struct RunPage: Sendable {
    /// One entry for each row that the server sent; `nil` for a row that cannot be read.
    let rows: [RunSummary?]
    let total: Int
    let offset: Int

    init(_ json: RunJSON, offset: Int) throws(RunFailure) {
        guard json["items"].isArray else { throw .unreadable }
        rows = json["items"].array.map { RunSummary($0) }
        total = json["total"].int ?? 0
        self.offset = offset
    }
}

/// Joins offset pages of a list that changes between two reads.
///
/// A new run moves every row down, so the next page repeats rows: the pager drops them by id.
/// A removed row moves every row up, so the next page would skip one. Each page therefore starts
/// one row early. When that row is not a known one, the pager refuses the page and the caller starts again.
struct RunPager {
    private(set) var rows: [RunSummary] = []
    private(set) var reachedEnd = false
    private var nextOffset = 0
    private var seen: Set<String> = []
    private let me: String

    init(me: String) {
        self.me = me
    }

    var requestOffset: Int { max(0, nextOffset - 1) }

    mutating func append(_ page: RunPage, checkOverlap: Bool = true) -> Bool {
        if checkOverlap, nextOffset > 0 {
            guard let first = page.rows.first else { return false }
            if let first, !seen.contains(first.id) { return false }
        }
        for row in page.rows.compactMap({ $0 }) where seen.insert(row.id).inserted {
            if isOwnRun(username: row.username, role: row.role, me: me) { rows.append(row) }
        }
        let next = page.offset + page.rows.count
        reachedEnd = next >= page.total || next <= nextOffset
        nextOffset = max(nextOffset, next)
        return true
    }
}
