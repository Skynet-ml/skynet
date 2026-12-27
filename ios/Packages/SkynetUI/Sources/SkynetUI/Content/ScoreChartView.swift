#if canImport(UIKit)
import Charts
import SwiftUI

/// The score of each version of a run and the best score until then. VoiceOver reads a summary.
public struct ScoreChartView: View {
    private let series: ScoreSeries
    @State private var selected: Int?
    @ScaledMetric private var height: CGFloat = 220

    public init(_ series: ScoreSeries) {
        self.series = series
    }

    public var body: some View {
        if series.summary == nil {
            SkynetText(spokenSummary, style: TypeTokens.secondary, color: ColorTokens.text2)
        } else {
            VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                legend
                chart
                    // The versions go from left to right, as on the web.
                    .environment(\.layoutDirection, .leftToRight)
                    .frame(height: min(height, 360))
                if let point = selected.flatMap(series.point(near:)) { details(point) }
            }
            .accessibilityElement()
            .accessibilityLabel(Localized.text("mobile.content.chart.title"))
            .accessibilityValue(spokenSummary)
        }
    }

    private var chart: some View {
        Chart {
            if let baseline = series.baseline {
                RuleMark(y: .value("baseline", baseline))
                    .foregroundStyle(ColorTokens.text3.color)
                    .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
            }
            ForEach(series.points.indices, id: \.self) { index in
                let point = series.points[index]
                if let score = point.score {
                    LineMark(
                        x: .value("version", point.version), y: .value("score", score), series: .value("line", "score")
                    )
                    .foregroundStyle(Self.scoreColor.color)
                    .lineStyle(StrokeStyle(lineWidth: 1.5))
                    PointMark(x: .value("version", point.version), y: .value("score", score))
                        .foregroundStyle(Self.scoreColor.color)
                        .symbolSize(20)
                }
                if let best = point.best {
                    LineMark(
                        x: .value("version", point.version), y: .value("score", best), series: .value("line", "best")
                    )
                    .interpolationMethod(.stepEnd)
                    .foregroundStyle(Self.bestColor.color)
                    .lineStyle(StrokeStyle(lineWidth: 2))
                }
            }
            if let point = selected.flatMap(series.point(near:)) {
                RuleMark(x: .value("version", point.version)).foregroundStyle(ColorTokens.input.color)
            }
        }
        .chartYScale(domain: .automatic(includesZero: true))
        .chartXSelection(value: $selected)
    }

    private static let scoreColor = ColorTokens.info
    private static let bestColor = ColorTokens.primary

    private var legend: some View {
        // At a large text size, the names go below each other.
        ViewThatFits(in: .horizontal) {
            HStack(spacing: SpacingTokens.lg) { legendItems }
            VStack(alignment: .leading, spacing: SpacingTokens.xs) { legendItems }
        }
    }

    @ViewBuilder private var legendItems: some View {
        legendItem("mobile.content.chart.version_score", Self.scoreColor)
        legendItem("mobile.content.chart.best", Self.bestColor)
        if series.baseline != nil { legendItem("mobile.content.chart.baseline", ColorTokens.text3) }
    }

    private func legendItem(_ key: String, _ color: ColorToken) -> some View {
        HStack(spacing: SpacingTokens.xs) {
            Capsule().fill(color.color).frame(width: 16, height: 2)
            SkynetText(Localized.text(key), style: TypeTokens.caption, color: ColorTokens.text2)
        }
    }

    private func details(_ point: ScoreSeries.Point) -> some View {
        var parts = [Localized.text("mobile.content.chart.version", String(point.version))]
        if let score = point.score { parts.append("\(Localized.text("mobile.content.chart.version_score")): \(text(score))") }
        if let best = point.best { parts.append("\(Localized.text("mobile.content.chart.best")): \(text(best))") }
        return SkynetText(parts.joined(separator: " · "), style: TypeTokens.caption, color: ColorTokens.text2)
    }

    private var spokenSummary: String {
        guard let summary = series.summary else { return Localized.text("mobile.content.chart.no_scores") }
        var sentences = [
            Localized.text("mobile.content.chart.versions", summary.versionCount),
            Localized.text("mobile.content.chart.best_summary", text(summary.best), String(summary.bestVersion)),
            Localized.text("mobile.content.chart.latest_summary", text(summary.latest), String(summary.latestVersion)),
        ]
        if let baseline = summary.baseline, let change = summary.change {
            sentences.append(Localized.text(
                "mobile.content.chart.baseline_summary", text(baseline), text(change, sign: .always(includingZero: false))
            ))
        }
        return sentences.joined(separator: ". ")
    }

    private func text(
        _ score: Double, sign: FloatingPointFormatStyle<Double>.Configuration.SignDisplayStrategy = .automatic
    ) -> String {
        score.formatted(.number.precision(.fractionLength(series.decimals)).sign(strategy: sign).locale(Localized.locale))
    }
}
#endif
