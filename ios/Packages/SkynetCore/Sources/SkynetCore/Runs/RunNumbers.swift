import Foundation

/// How the app writes the numbers of a run. The caller gives the locale of the app's texts.
public enum RunNumbers {
    /// Cents as dollars. An amount below one cent keeps up to four digits, so that it does not read as zero.
    public static func money(_ cents: Decimal, locale: Locale) -> String {
        let dollars = cents / 100
        let isTiny = dollars != 0 && abs(dollars) < Decimal(sign: .plus, exponent: -2, significand: 1)
        return dollars.formatted(
            .currency(code: "USD").precision(.fractionLength(isTiny ? 2...4 : 2...2))
                // The web rounds a half cent up.
                .rounded(rule: .toNearestOrAwayFromZero).locale(locale))
    }

    /// The work time with its two largest units.
    public static func time(_ seconds: Double, locale: Locale) -> String {
        Duration.seconds(max(0, seconds).rounded()).formatted(
            .units(allowed: [.days, .hours, .minutes, .seconds], width: .abbreviated, maximumUnitCount: 2)
                .locale(locale))
    }

    public static func count(_ value: Int, locale: Locale) -> String {
        value.formatted(.number.locale(locale))
    }
}

/// The scores of one run as text. All have the same number of digits, as on the web: four at most,
/// or up to six when two different scores would look equal.
public struct RunScoreText: Sendable, Equatable {
    public let start: String?
    public let now: String?
    /// With its sign, such as `+0.3`.
    public let change: String?

    public init(_ scores: RunScores, locale: Locale) {
        let values = [scores.start, scores.now, scores.improvement].compactMap { $0 }
        let digits = Self.digits(values)
        func text(_ value: Double, sign: FloatingPointFormatStyle<Double>.Configuration.SignDisplayStrategy) -> String {
            // A value that rounds to zero must not read as -0.
            let isZero = Self.rounded(value, digits) == 0
            return (isZero ? 0 : value).formatted(
                .number.precision(.fractionLength(digits)).sign(strategy: sign).locale(locale))
        }
        start = scores.start.map { text($0, sign: .automatic) }
        now = scores.now.map { text($0, sign: .automatic) }
        change = scores.improvement.map { text($0, sign: .always()) }
    }

    static func digits(_ values: [Double]) -> Int {
        let values = Set(values + [0])
        func shown(_ digits: Int) -> Int { Set(values.map { rounded($0, digits) }).count }
        var digits = (0...4).first { digits in values.allSatisfy { rounded($0, digits) == rounded($0, 4) } } ?? 4
        while digits < 6, shown(digits) < shown(6) { digits += 1 }
        return digits
    }

    private static func rounded(_ value: Double, _ digits: Int) -> Double {
        let scale = pow(10, Double(digits))
        // Two paths to one decimal value can differ in the last bit; the division gives one result.
        return (value * scale).rounded() / scale
    }
}
