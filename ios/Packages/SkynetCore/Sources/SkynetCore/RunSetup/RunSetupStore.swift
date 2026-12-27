import Foundation

/// A setup with no run yet.
struct RunSetupOpen: Codable, Equatable {
    let conversationID: String
    /// What the person picked before the chat. `nil` for a chat that already had a setup.
    let pick: RunSetupPick?
}

/// What the run setup keeps on the phone between two app starts.
@MainActor
public final class RunSetupStore {
    private let defaults: UserDefaults
    public let account: String

    /// - Parameter account: The signed-in person. Another person on the same phone gets other values.
    public init(defaults: UserDefaults = .standard, account: String) {
        self.defaults = defaults
        self.account = account
    }

    /// The lease id of this installed app.
    public var writer: String {
        let key = "run_setup.writer"
        if let writer = defaults.string(forKey: key) { return writer }
        let writer = "phone-\(UUID().uuidString)"
        defaults.set(writer, forKey: key)
        return writer
    }

    public var recent: [RunSetupPick] {
        get { read("recent") ?? [] }
        set { write(newValue, "recent") }
    }

    /// The starts with an open result, by chat.
    public private(set) var pendingStarts: [String: RunSetupPendingStart] {
        get { read("pending") ?? [:] }
        set { write(newValue, "pending") }
    }

    public func keep(_ start: RunSetupPendingStart?, conversationID: String) {
        guard pendingStarts[conversationID] != start else { return }
        pendingStarts[conversationID] = start
    }

    /// What this phone did with the agent's changes, by chat. A chat leaves with the start of its run.
    private var patchRecords: [String: RunSetupPatchRecord] {
        get { read("patches") ?? [:] }
        set { write(newValue, "patches") }
    }

    func patchRecord(_ conversationID: String) -> RunSetupPatchRecord? { patchRecords[conversationID] }

    func keepPatches(_ record: RunSetupPatchRecord?, conversationID: String) {
        var records = patchRecords
        records[conversationID] = record
        while records.count > 20, let oldest = records.min(by: { $0.value.usedAt < $1.value.usedAt })?.key {
            records[oldest] = nil
        }
        patchRecords = records
    }

    /// The chat of the last setup, until its run starts. The app can end in the middle of a turn.
    var openSetup: RunSetupOpen? {
        get { read("open") }
        set { write(newValue, "open") }
    }

    /// The setup has a run now, or it is gone.
    func endSetup(_ conversationID: String) {
        keepPatches(nil, conversationID: conversationID)
        if openSetup?.conversationID == conversationID { openSetup = nil }
    }

    /// Sign-out and account deletion call this.
    public func removeAll() {
        for name in ["recent", "pending", "patches", "open"] { defaults.removeObject(forKey: key(name)) }
    }

    private func key(_ name: String) -> String { "run_setup.\(name).\(account)" }

    private func read<Value: Decodable>(_ name: String) -> Value? {
        defaults.data(forKey: key(name)).flatMap { try? JSONDecoder().decode(Value.self, from: $0) }
    }

    private func write(_ value: some Encodable, _ name: String) {
        defaults.set(try? JSONEncoder().encode(value), forKey: key(name))
    }
}
