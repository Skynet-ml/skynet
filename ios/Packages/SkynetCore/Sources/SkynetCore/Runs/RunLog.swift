import Foundation

/// One row of a run's log. `id` rises over all runs, in write order.
public struct RunLogLine: Sendable, Equatable, Identifiable {
    public let id: Int
    public let time: Date?
    public let level: String
    public let source: String
    public let message: String
    public let candidate: String?

    public var isError: Bool { ["ERROR", "CRITICAL"].contains(level.uppercased()) }
    public var isWarning: Bool { level.uppercased() == "WARNING" }

    init?(_ json: RunJSON) {
        guard let id = json["id"].int else { return nil }
        self.id = id
        time = json["timestamp"].date
        level = json["level"].string ?? ""
        source = json["source"].string ?? "host"
        message = json["message"].string ?? ""
        candidate = json["candidate"].string
    }
}

/// The log that the phone holds: each row once, in write order.
struct RunLog: Sendable, Equatable {
    /// Writers share one id sequence, so a row can appear after a row with a higher id. The server's
    /// stream looks back this far for such rows, but never behind the cursor that a client sends.
    /// The phone therefore asks again for this many ids and drops the rows that it holds.
    static let overlap = 300

    private(set) var lines: [RunLogLine] = []
    /// The highest id of an unbroken read: a whole log or a stream batch. A delta answer does not
    /// move it, because the delta cursor is a position and can miss a late row.
    private var readThrough = 0

    /// The cursor for the next stream, or `nil` for the start of the log.
    var resumeAfter: Int? {
        readThrough > Self.overlap ? readThrough - Self.overlap : nil
    }

    mutating func appendStreamed(_ batch: [RunLogLine]) {
        merge(batch)
        readThrough = max(readThrough, batch.map(\.id).max() ?? 0)
    }

    mutating func appendDelta(_ batch: [RunLogLine]) {
        merge(batch)
    }

    /// Takes a whole log from the detail route, and keeps rows that the stream brought after it.
    ///
    /// Returns true when held rows are not in the answer. The web can restart a run, which deletes its
    /// log. An open stream must then start again, because it does not send a dropped row twice.
    mutating func replace(with whole: [RunLogLine]) -> Bool {
        let ids = Set(whole.map(\.id))
        let last = ids.max() ?? 0
        let kept = whole.isEmpty ? [] : lines.filter { $0.id > last }
        let dropped = lines.count - kept.count > lines.count { ids.contains($0.id) }
        lines = kept
        merge(whole)
        readThrough = dropped ? last : max(readThrough, last)
        return dropped
    }

    private mutating func merge(_ batch: [RunLogLine]) {
        var held = Set<Int>()
        // Most batches follow the held rows, so only the tail that a batch can touch is compared.
        guard let first = batch.map(\.id).min() else { return }
        let start = lines.lastIndex { $0.id < first }.map { $0 + 1 } ?? 0
        for line in lines[start...] { held.insert(line.id) }
        let fresh = batch.filter { held.insert($0.id).inserted }
        guard !fresh.isEmpty else { return }
        lines.replaceSubrange(start..., with: (lines[start...] + fresh).sorted { $0.id < $1.id })
    }
}

extension Array {
    fileprivate func count(_ matches: (Element) -> Bool) -> Int {
        reduce(0) { $0 + (matches($1) ? 1 : 0) }
    }
}
