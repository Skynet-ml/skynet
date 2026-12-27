/// The part of the preference routes that the phone uses: event type -> channel -> on.
struct PreferenceGrid: Codable, Sendable {
    var grid: [String: [String: Bool]]
    /// Whether the server can send to an iPhone. Only an answer has it.
    var isConfigured: Bool?

    enum CodingKeys: String, CodingKey {
        case grid
        case isConfigured = "ios_configured"
    }
}

/// The iPhone column of the notification settings.
public actor PushPreferences {
    public struct Row: Equatable, Sendable {
        public let eventType: String
        public let isOn: Bool

        public init(eventType: String, isOn: Bool) {
            self.eventType = eventType
            self.isOn = isOn
        }

        /// The catalog key of the event's name.
        public var labelKey: String { PushPreferences.labelKey(eventType) }
    }

    static let chatEventTypes = ["approval_needed", "question", "answer_ready"]

    static func labelKey(_ eventType: String) -> String { "mobile.push.event.\(eventType)" }

    /// The order of the web grid, with the chat events first. `product_news` is absent
    /// because it never sends a push.
    public static let eventTypes =
        chatEventTypes + ["budget_near", "failed", "finished", "new_best", "stuck", "shared"]

    private static let channel = "ios"

    private let client: NotificationClient
    private var calls = SerialCalls()
    private var stored: [String: Bool] = [:]
    private var isConfigured = false
    private var saving: [String: (isOn: Bool, press: Int)] = [:]
    private var presses = 0

    public init(account: SessionAccount, transport: any NotificationTransport) {
        client = NotificationClient(transport: transport, account: account)
    }

    /// Only the events that the server has in the iPhone column.
    public var rows: [Row] {
        Self.eventTypes.compactMap { event in
            stored[event].map { Row(eventType: event, isOn: saving[event]?.isOn ?? $0) }
        }
    }

    /// Whether a push can come at all. Without it, the switches do nothing.
    public var isAvailable: Bool { isConfigured && !rows.isEmpty }

    public func load() async throws {
        try await calls.add { try await self.read() }.value
    }

    /// Changes one switch at once. When the server refuses, the switch goes back and this throws.
    public func set(_ eventType: String, isOn: Bool) async throws {
        guard Self.eventTypes.contains(eventType), stored[eventType] != nil else { return }
        presses += 1
        let press = presses
        saving[eventType] = (isOn, press)
        defer {
            // A newer press on the same switch still waits.
            if saving[eventType]?.press == press { saving[eventType] = nil }
        }
        try await calls.add { try await self.save(eventType, isOn) }.value
    }

    private func read() async throws {
        keep(try await client.preferences())
    }

    private func save(_ eventType: String, _ isOn: Bool) async throws {
        keep(try await client.updatePreferences(PreferenceGrid(grid: [eventType: [Self.channel: isOn]])))
    }

    private func keep(_ answer: PreferenceGrid) {
        stored = answer.grid.compactMapValues { $0[Self.channel] }
        isConfigured = answer.isConfigured ?? false
    }
}
