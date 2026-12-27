import Foundation

extension JSONDecoder {
    /// Reads an answer of the server into its generated type.
    public static func skynetServer() -> JSONDecoder {
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .custom { decoder in
            let text = try decoder.singleValueContainer().decode(String.self)
            guard let date = Date(serverText: text) else {
                throw DecodingError.dataCorrupted(
                    .init(codingPath: decoder.codingPath, debugDescription: "Not a date of the server"))
            }
            return date
        }
        return decoder
    }
}

extension Date {
    /// The server writes a fraction only when it has one, and up to six digits. The ISO 8601 strategies of
    /// Foundation take either a fraction or none.
    init?(serverText text: String) {
        let parts = text.split(separator: ".", maxSplits: 1)
        guard let whole = parts.first else { return nil }
        let digits = parts.count > 1 ? parts[1].prefix(while: \.isNumber) : ""
        var zone = parts.count > 1 ? String(parts[1].dropFirst(digits.count)) : ""
        // A database without time zones gives UTC with no mark.
        if zone.isEmpty, !whole.hasSuffix("Z"), !whole.suffix(6).contains(where: { "+-".contains($0) }) { zone = "Z" }
        guard let date = try? Date(String(whole) + zone, strategy: .iso8601) else { return nil }
        self = date.addingTimeInterval(Double("0." + digits) ?? 0)
    }
}
