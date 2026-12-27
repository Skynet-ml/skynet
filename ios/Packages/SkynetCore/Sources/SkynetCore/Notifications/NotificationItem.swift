import Foundation

public struct NotificationItem: Identifiable, Equatable, Sendable {
    /// The facts that choose the text of a row. Each one can be absent.
    public struct Facts: Equatable, Sendable {
        public var score: Double?
        public var delta: Double?
        public var spent: Double?
        public var limit: Double?
        public var duration: Double?
        public var noScore = false
        public var stopCause: String?
        public var actor: String?
        public var kind: String?
        public var detail: String?
    }

    public let id: String
    /// A string, because a newer server can send a type that this app does not know.
    public let eventType: String
    public let title: String
    public let facts: Facts
    public let link: String?
    public let urgent: Bool
    public let createdAt: Date
    public internal(set) var readAt: Date?

    public var target: PushTarget { PushTarget(path: link) }
    public var isUnread: Bool { readAt == nil }
}

struct NotificationPage: Decodable {
    let items: [NotificationItem]
    let nextCursor: String?

    enum CodingKeys: String, CodingKey {
        case items
        case nextCursor = "next_cursor"
    }
}

extension NotificationItem: Decodable {
    enum CodingKeys: String, CodingKey {
        case id, title, facts, link, urgent
        case eventType = "event_type"
        case createdAt = "created_at"
        case readAt = "read_at"
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(String.self, forKey: .id)
        eventType = try values.decode(String.self, forKey: .eventType)
        title = try values.decode(String.self, forKey: .title)
        facts = try values.decode(Facts.self, forKey: .facts)
        link = try values.decodeIfPresent(String.self, forKey: .link)
        urgent = try values.decode(Bool.self, forKey: .urgent)
        createdAt = try Self.date(values.decode(String.self, forKey: .createdAt), values, .createdAt)
        readAt = try values.decodeIfPresent(String.self, forKey: .readAt).map { try Self.date($0, values, .readAt) }
    }

    /// The server sends zero to six fraction digits, and `ISO8601DateFormatter` needs one fixed
    /// form. So the fraction is read apart. `Inbox.clear` needs it to compare two items.
    private static func date(
        _ text: String, _ values: KeyedDecodingContainer<CodingKeys>, _ key: CodingKeys
    ) throws -> Date {
        let fraction = text.range(of: #"\.\d+"#, options: .regularExpression)
        let whole = fraction.map { text.replacingCharacters(in: $0, with: "") } ?? text
        guard let date = ISO8601DateFormatter().date(from: whole) else {
            throw DecodingError.dataCorruptedError(forKey: key, in: values, debugDescription: "Not a date")
        }
        return date.addingTimeInterval(fraction.flatMap { Double("0" + text[$0]) } ?? 0)
    }
}

extension NotificationItem.Facts: Decodable {
    enum CodingKeys: String, CodingKey {
        case score, delta, spent, limit, duration, actor, kind, detail
        case noScore = "no_score"
        case stopCause = "stop_cause"
    }

    /// The server's facts have no fixed schema, so a wrong type counts as an absent fact.
    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        func number(_ key: CodingKeys) -> Double? { try? values.decode(Double.self, forKey: key) }
        func text(_ key: CodingKeys) -> String? { try? values.decode(String.self, forKey: key) }
        score = number(.score)
        delta = number(.delta)
        spent = number(.spent)
        limit = number(.limit)
        duration = number(.duration)
        noScore = (try? values.decode(Bool.self, forKey: .noScore)) ?? false
        stopCause = text(.stopCause)
        actor = text(.actor)
        kind = text(.kind)
        detail = text(.detail)
    }
}
