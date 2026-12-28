import Testing
@testable import SkynetUI

@Suite struct ScoreSeriesTests {
    @Test func bestIsTheHighestScoreUntilThen() {
        let series = ScoreSeries(
            candidates: [.init(id: 0, score: nil), .init(id: 1, score: 0.5), .init(id: 2, score: 0.4), .init(id: 3, score: .nan),
                         .init(id: 4, score: 0.75), .init(id: nil, score: 0.75)],
            baseline: 0.25
        )
        #expect(series.points.map(\.version) == [1, 2, 3, 4, 5, 6])
        #expect(series.points.map(\.score) == [nil, 0.5, 0.4, nil, 0.75, 0.75])
        #expect(series.points.map(\.best) == [nil, 0.5, 0.5, 0.5, 0.75, 0.75])
        #expect(series.summary == ScoreSeries.Summary(
            versionCount: 6, scoredCount: 4, baseline: 0.25, best: 0.75, bestVersion: 5, latest: 0.75, latestVersion: 6, change: 0.5
        ))
        #expect(series.decimals == 2)
    }

    @Test func bestIsTheLowestScoreWhenTheRunMinimizes() {
        let series = ScoreSeries(candidates: [.init(id: 0, score: 9), .init(id: 1, score: 7), .init(id: 2, score: 8)],
                                 baseline: 10, isLowerBetter: true)
        #expect(series.points.map(\.best) == [9, 7, 7])
        #expect(series.summary?.bestVersion == 2)
        #expect(series.summary?.change == -3)
    }

    @Test func noScoreGivesNoSummary() {
        #expect(ScoreSeries(candidates: []).summary == nil)
        let series = ScoreSeries(candidates: [.init(id: Int.max, score: nil)], baseline: .infinity)
        #expect(series.summary == nil && series.baseline == nil && series.points.count == 1)
    }

    /// The values of the web's test for `scoreDecimals`.
    @Test(arguments: [
        ([], 0), ([1, 2], 0), ([0.5, 0.25], 2), ([0.1 + 0.2, 0.3], 1), ([0.123456789], 4), ([0.00001], 5), ([0.50001, 0.5], 5),
    ] as [([Double], Int)])
    func decimalsShowEachDifference(values: [Double], decimals: Int) {
        #expect(ScoreSeries.decimals(for: values) == decimals)
    }

    @Test func touchFindsTheNearestVersion() {
        let series = ScoreSeries(candidates: [.init(id: 0, score: 1), .init(id: 4, score: 2)])
        #expect([Int.min + 9, 2, 4, 99].map { series.point(near: $0)?.version } == [1, 1, 5, 5])
        #expect(ScoreSeries(candidates: []).point(near: 1) == nil)
    }
}
