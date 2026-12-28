import Foundation

/// One row of the conversation list.
public struct ChatSummary: Sendable, Equatable, Identifiable {
    public enum Activity: String, Sendable {
        case idle, working
        /// The chat waits for the person: a question or an approval.
        case waiting
    }

    public let id: String
    public internal(set) var title: String
    /// The server puts pinned chats before all others.
    public internal(set) var isPinned: Bool
    public let updatedAt: Date?
    let createdAt: Date?
    public internal(set) var activity: Activity
    /// The turn that runs now.
    public let turnID: String?

    init?(_ json: ChatJSON) {
        guard let object = json.object, let id = object["id"]?.string, !id.isEmpty else { return nil }
        self.id = id
        title = object["title"]?.string ?? ""
        isPinned = object["pinned"]?.bool ?? false
        updatedAt = object["updated_at"]?.date
        createdAt = object["created_at"]?.date
        activity = object["activity"]?.string.flatMap(Activity.init) ?? .idle
        turnID = object["turn_id"]?.string
    }
}

extension ChatJSON {
    /// A server time. Python writes microseconds, and it leaves the zone out of a naive (UTC) time.
    var date: Date? {
        guard let text = string, let time = text.firstIndex(where: { $0 == "T" || $0 == " " }) else { return nil }
        let clock = text[text.index(after: time)...]
        let zoneStart = clock.firstIndex { "Z+-".contains($0) } ?? clock.endIndex
        let zone = zoneStart == clock.endIndex ? "Z" : String(clock[zoneStart...])
        let parts = clock[..<zoneStart].split(separator: ".", maxSplits: 1)
        guard let seconds = parts.first,
            let whole = try? Date("\(text[..<time])T\(seconds)\(zone)", strategy: .iso8601)
        else { return nil }
        return whole.addingTimeInterval(parts.count == 2 ? Double("0.\(parts[1])") ?? 0 : 0)
    }
}
