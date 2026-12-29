/// Growing delays from 1 to 300 seconds. The random part keeps phones from calling together.
struct RelayBackoff {
    private var failures = 0
    let random: @Sendable () -> Double

    init(random: @escaping @Sendable () -> Double) {
        self.random = random
    }

    /// Returns the next delay. `random` gives a value from 0 up to 1.
    mutating func next() -> Duration {
        failures += 1
        let ceiling = min(300, Double(1 << min(failures, 9)))
        return .milliseconds(Int(ceiling * (1 + random()) / 2 * 1000))
    }

    mutating func reset() {
        failures = 0
    }
}

/// The last ids of a stream, to skip a repeat.
struct RecentIDs {
    private static let limit = 512
    private var order: [String] = []
    private var ids: Set<String> = []

    func contains(_ id: String) -> Bool { ids.contains(id) }

    mutating func insert(_ id: String) {
        guard ids.insert(id).inserted else { return }
        order.append(id)
        if order.count > Self.limit { ids.remove(order.removeFirst()) }
    }
}
