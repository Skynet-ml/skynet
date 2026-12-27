import Foundation

/// What the run setup keeps on the phone between two app starts.
@MainActor
public final class RunSetupStore {
    private let defaults: UserDefaults
    private let account: String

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

    /// Sign-out and account deletion call this.
    public func removeAll() {
        for name in ["recent", "pending"] { defaults.removeObject(forKey: key(name)) }
    }

    private func key(_ name: String) -> String { "run_setup.\(name).\(account)" }

    private func read<Value: Decodable>(_ name: String) -> Value? {
        defaults.data(forKey: key(name)).flatMap { try? JSONDecoder().decode(Value.self, from: $0) }
    }

    private func write(_ value: some Encodable, _ name: String) {
        defaults.set(try? JSONEncoder().encode(value), forKey: key(name))
    }
}
