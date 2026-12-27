/// One event of a `text/event-stream` response.
public struct ServerSentEvent: Equatable, Sendable {
    /// The event name; `message` when the server sends none.
    public var name: String
    public var data: String
    /// The newest `id` of the stream. It stays set for later events that have no `id`.
    public var lastEventID: String

    public init(name: String = "message", data: String, lastEventID: String = "") {
        self.name = name
        self.data = data
        self.lastEventID = lastEventID
    }
}

/// Bytes in, events out, by the WHATWG event stream rules.
///
/// The parser splits lines on bytes and decodes only full lines. A chunk can thus end
/// in the middle of a UTF-8 character or between CR and LF.
/// The end of the input needs no call: the rules drop an event without its blank line.
public struct ServerSentEventParser: Sendable {
    /// The line or event is larger than the limit. The stream cannot continue.
    public struct EventTooLarge: Error, Equatable {}

    /// The newest `retry` value, in milliseconds.
    public private(set) var retryMilliseconds: Int?

    private let maximumEventBytes: Int
    private var line: [UInt8] = []
    private var isFirstLine = true
    private var skipsLineFeed = false
    private var name = ""
    private var data = ""
    private var pendingID = ""
    private var lastEventID = ""

    public init(maximumEventBytes: Int = 16 * 1024 * 1024) {
        self.maximumEventBytes = maximumEventBytes
    }

    public mutating func append(_ bytes: some Sequence<UInt8>) throws(EventTooLarge) -> [ServerSentEvent] {
        var events: [ServerSentEvent] = []
        for byte in bytes {
            let endsCarriageReturn = skipsLineFeed && byte == UInt8(ascii: "\n")
            skipsLineFeed = false
            if endsCarriageReturn { continue }

            switch byte {
            case UInt8(ascii: "\r"), UInt8(ascii: "\n"):
                skipsLineFeed = byte == UInt8(ascii: "\r")
                if let event = endLine() { events.append(event) }
            default:
                guard line.count + data.utf8.count < maximumEventBytes else { throw EventTooLarge() }
                line.append(byte)
            }
        }
        return events
    }

    private mutating func endLine() -> ServerSentEvent? {
        defer {
            line.removeAll(keepingCapacity: true)
            isFirstLine = false
        }
        var content = line[...]
        if isFirstLine, content.starts(with: [0xEF, 0xBB, 0xBF]) { content = content.dropFirst(3) }
        if content.isEmpty { return endEvent() }

        let colon = content.firstIndex(of: UInt8(ascii: ":")) ?? content.endIndex
        var value = content[colon...].dropFirst()
        if value.first == UInt8(ascii: " ") { value = value.dropFirst() }

        switch String(decoding: content[..<colon], as: UTF8.self) {
        case "event":
            name = String(decoding: value, as: UTF8.self)
        case "data":
            data += String(decoding: value, as: UTF8.self)
            data += "\n"
        case "id" where !value.contains(0):
            pendingID = String(decoding: value, as: UTF8.self)
        case "retry" where value.allSatisfy { (UInt8(ascii: "0")...UInt8(ascii: "9")).contains($0) }:
            retryMilliseconds = Int(String(decoding: value, as: UTF8.self)) ?? retryMilliseconds
        default:
            break
        }
        return nil
    }

    private mutating func endEvent() -> ServerSentEvent? {
        defer {
            name = ""
            data = ""
        }
        lastEventID = pendingID
        guard !data.isEmpty else { return nil }
        return ServerSentEvent(
            name: name.isEmpty ? "message" : name,
            data: String(data.dropLast()),
            lastEventID: lastEventID
        )
    }
}
