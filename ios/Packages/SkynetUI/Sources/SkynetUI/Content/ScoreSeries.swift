import Foundation

/// The data of the score chart of a run: the score of each version and the best score until then.
public struct ScoreSeries: Equatable, Sendable {
    public struct Candidate: Equatable, Sendable {
        /// The id counts from 0. The place in the list counts when there is no usable id.
        public let id: Int?
        /// `nil` when the version has no score yet, or its check failed.
        public let score: Double?

        public init(id: Int?, score: Double?) {
            self.id = id
            self.score = score
        }
    }

    public struct Point: Equatable, Sendable {
        /// The number that the user sees; it counts from 1.
        public let version: Int
        public let score: Double?
        /// `nil` until the first score.
        public let best: Double?
    }

    /// The facts for the VoiceOver text. The view makes the words.
    public struct Summary: Equatable, Sendable {
        public let versionCount: Int
        public let scoredCount: Int
        public let baseline: Double?
        public let best: Double
        public let bestVersion: Int
        public let latest: Double
        public let latestVersion: Int
        /// Positive when the best version is better than the baseline, also when a lower score is better.
        public let gain: Double?
    }

    public let points: [Point]
    public let baseline: Double?
    public let isLowerBetter: Bool
    /// `nil` when no version has a score.
    public let summary: Summary?
    /// Each score of the run shows this many decimals, so that equal digits mean equal scores.
    public let decimals: Int

    public init(candidates: [Candidate], baseline: Double? = nil, isLowerBetter: Bool = false) {
        let baseline = baseline.flatMap { $0.isFinite ? $0 : nil }
        var points: [Point] = []
        var best: (score: Double, version: Int)?
        var latest: (score: Double, version: Int)?
        var scoredCount = 0
        for candidate in candidates {
            let version = (candidate.id.flatMap { (0..<1_000_000_000).contains($0) ? $0 : nil } ?? points.count) + 1
            let score = candidate.score.flatMap { $0.isFinite ? $0 : nil }
            if let score {
                scoredCount += 1
                latest = (score, version)
                if best.map({ isLowerBetter ? score < $0.score : score > $0.score }) ?? true { best = (score, version) }
            }
            points.append(Point(version: version, score: score, best: best?.score))
        }
        let gain = best.flatMap { best in baseline.map { isLowerBetter ? $0 - best.score : best.score - $0 } }
        self.points = points
        self.baseline = baseline
        self.isLowerBetter = isLowerBetter
        if let best, let latest {
            summary = Summary(
                versionCount: points.count, scoredCount: scoredCount, baseline: baseline,
                best: best.score, bestVersion: best.version, latest: latest.score, latestVersion: latest.version, gain: gain
            )
        } else {
            summary = nil
        }
        decimals = Self.decimals(for: points.compactMap(\.score) + [baseline, gain].compactMap { $0 })
    }

    /// The version that a touch on the chart means.
    func point(near version: Int) -> Point? {
        points.min { abs($0.version - version) < abs($1.version - version) }
    }

    /// The same rule as `scoreDecimals` on the web: 4 at most, or 6 when two scores would look equal.
    static func decimals(for values: [Double]) -> Int {
        let scores = Set(values + [0])
        func shown(_ decimals: Int) -> Set<String> {
            Set(scores.map { score in
                let text = String(format: "%.\(decimals)f", score)
                // "-0.00" and "0.00" look like two scores and are one.
                return text.contains { ("1"..."9").contains($0) } ? text : "0"
            })
        }
        var needed = 0
        for text in shown(4) {
            let fraction = text.split(separator: ".").dropFirst().first ?? ""
            needed = max(needed, fraction.count - fraction.reversed().prefix { $0 == "0" }.count)
        }
        let most = shown(6).count
        while needed < 6, shown(needed).count < most { needed += 1 }
        return needed
    }
}
