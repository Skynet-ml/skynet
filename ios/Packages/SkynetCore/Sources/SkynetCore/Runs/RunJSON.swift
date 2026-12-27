import Foundation

/// A lenient view of one JSON value. Every read is optional, so an unknown field, a missing field
/// or a changed type gives `nil` and never fails the answer around it.
struct RunJSON {
    private let value: Any?

    init(_ value: Any?) {
        self.value = value
    }

    init(data: Data) throws(RunFailure) {
        guard let value = try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]) else {
            throw .unreadable
        }
        self.value = value
    }

    subscript(key: String) -> RunJSON {
        RunJSON((value as? [String: Any])?[key])
    }

    var isObject: Bool { value is [String: Any] }
    var isPresent: Bool { value != nil && !(value is NSNull) }
    var isArray: Bool { value is [Any] }
    var object: [String: RunJSON] { (value as? [String: Any] ?? [:]).mapValues { RunJSON($0) } }
    var array: [RunJSON] { (value as? [Any] ?? []).map { RunJSON($0) } }
    var string: String? { value as? String }
    var bool: Bool? { value as? Bool }

    var int: Int? {
        if let number = value as? Int { return number }
        return (value as? String).flatMap { Int($0) }
    }

    var double: Double? {
        guard let number = value as? Double, number.isFinite else { return nil }
        return number
    }

    /// Money. The detail route and the streams send the server's `Decimal` as a string, usage sends a number.
    var decimal: Decimal? {
        if let text = value as? String { return Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) }
        return double.flatMap { Decimal(string: String($0), locale: Locale(identifier: "en_US_POSIX")) }
    }

    /// A server time. Python writes microseconds, and it leaves the zone out of a naive (UTC) time.
    var date: Date? {
        guard let text = value as? String, let time = text.firstIndex(where: { $0 == "T" || $0 == " " }) else {
            return nil
        }
        let clock = text[text.index(after: time)...]
        let zoneStart = clock.firstIndex { $0 == "Z" || $0 == "+" || $0 == "-" } ?? clock.endIndex
        let zone = zoneStart == clock.endIndex ? "Z" : String(clock[zoneStart...])
        let parts = clock[..<zoneStart].split(separator: ".", maxSplits: 1)
        guard let seconds = parts.first,
            let whole = try? Date("\(text[..<time])T\(seconds)\(zone)", strategy: .iso8601)
        else { return nil }
        let fraction = parts.count == 2 ? Double("0.\(parts[1])") ?? 0 : 0
        return whole.addingTimeInterval(fraction)
    }
}
