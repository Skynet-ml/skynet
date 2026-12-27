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
    /// The person's own runs, newest first.
    private(set) var rows: [RunSummary] = []
    private(set) var reachedEnd = false
    /// Each row as the server lists it, also one that the app does not show. `nil` is a row that cannot be read.
    private var entries: [RunSummary?] = [] {
        didSet {
            rows = entries.compactMap { $0 }.filter { isOwnRun(username: $0.username, role: $0.role, me: me) }
        }
    }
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
        // The first row of a later page repeats the row before it, also when it cannot be read.
        let new = nextOffset > 0 && page.rows.first.map({ $0 == nil }) == true ? page.rows.dropFirst() : page.rows[...]
        entries += new.filter { row in row.map { seen.insert($0.id).inserted } ?? true }
        let next = page.offset + page.rows.count
        reachedEnd = next >= page.total || next <= nextOffset
        nextOffset = max(nextOffset, next)
        return true
    }

    /// Puts the newest page above the older rows that are already loaded.
    ///
    /// Without a common row, or when the count does not fit, rows can be missing between them. The list then
    /// starts again from this page.
    mutating func mergeHead(_ page: RunPage) {
        let ids = Set(page.rows.compactMap { $0?.id })
        if let last = entries.lastIndex(where: { $0.map { ids.contains($0.id) } ?? false }) {
            let merged = page.rows + entries[(last + 1)...]
            if reachedEnd ? merged.count == page.total : merged.count < page.total {
                entries = merged
                seen = Set(merged.compactMap { $0?.id })
                nextOffset = merged.count
                return
            }
        }
        self = RunPager(me: me)
        _ = append(page)
    }

    /// The place of a run in the server's list.
    func index(of id: String) -> Int? { entries.firstIndex { $0?.id == id } }

    /// Takes the new state of loaded rows from a page around the run `id`. When the page does not have that run,
    /// it was deleted or the filter no longer takes it.
    mutating func update(_ page: RunPage, around id: String) {
        let new = Dictionary(
            page.rows.compactMap { $0 }.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        entries = entries.map { row in row.flatMap { new[$0.id] } ?? row }
        guard new[id] == nil, let index = index(of: id) else { return }
        entries.remove(at: index)
        seen.remove(id)
        nextOffset = entries.count
    }

    mutating func setStatus(_ status: [String: RunStatus]) {
        for index in entries.indices {
            if let id = entries[index]?.id, let new = status[id], entries[index]?.status != new {
                entries[index]?.status = new
            }
        }
    }
}
