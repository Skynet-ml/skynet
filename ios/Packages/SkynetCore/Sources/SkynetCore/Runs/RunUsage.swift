import Foundation

/// The tokens and cost of a run.
public struct RunUsage: Sendable, Equatable {
    public enum Grouping: Sendable {
        case role, model
    }

    public struct Total: Sendable, Equatable {
        /// What Skynet charged, in cents.
        public fileprivate(set) var chargedCents: Decimal = 0
        public fileprivate(set) var calls = 0
        public fileprivate(set) var inputTokens = 0
        public fileprivate(set) var outputTokens = 0
        public fileprivate(set) var cachedInputTokens = 0
        /// Calls with no known token count. Above zero, the token counts are only a part.
        public fileprivate(set) var callsWithoutTokens = 0
        public fileprivate(set) var ownKeyCalls = 0
        /// What the person's own provider billed. `nil` when one call has no known cost. Not in `chargedCents`.
        public fileprivate(set) var ownKeyCents: Decimal? = 0
    }

    public struct Group: Sendable, Equatable, Identifiable {
        /// The role or the model; a role for costs that no model made. `nil` when the server does not know it.
        public let key: String?
        /// True for sandbox, setup and rounding costs.
        public let isModelWork: Bool
        public let total: Total
        public var id: String { "\(isModelWork)-\(key ?? "")" }
    }

    fileprivate struct Row: Sendable, Equatable {
        let role: String
        let model: String?
        let total: Total
    }

    private let rows: [Row]
    /// The run ended, but some calls still wait for their final cost.
    public let isSettling: Bool
    public let usesOwnKey: Bool

    init(_ json: RunJSON) throws(RunFailure) {
        guard json["rows"].isArray else { throw .unreadable }
        rows = json["rows"].array.map { Row($0) }
        isSettling = json["settling"].bool ?? false
        usesOwnKey = json["own_key"].bool ?? false
    }

    public var total: Total { Self.sum(rows) }

    /// Model work first, by cost, then the other costs.
    public func groups(by grouping: Grouping) -> [Group] {
        struct Key: Hashable {
            let name: String?
            let isModelWork: Bool
        }
        let grouped = Dictionary(grouping: rows) { row in
            let isModelWork = !["sandbox", "setup", "rounding"].contains(row.role)
            return Key(name: isModelWork && grouping == .model ? row.model : row.role, isModelWork: isModelWork)
        }
        return grouped.map { Group(key: $0.key.name, isModelWork: $0.key.isModelWork, total: Self.sum($0.value)) }
            .sorted { left, right in
                if left.isModelWork != right.isModelWork { return left.isModelWork }
                if left.total.chargedCents != right.total.chargedCents {
                    return left.total.chargedCents > right.total.chargedCents
                }
                return (left.key ?? "") < (right.key ?? "")
            }
    }

    private static func sum(_ rows: [Row]) -> Total {
        rows.reduce(into: Total()) { sum, row in
            sum.chargedCents += row.total.chargedCents
            sum.calls += row.total.calls
            sum.inputTokens += row.total.inputTokens
            sum.outputTokens += row.total.outputTokens
            sum.cachedInputTokens += row.total.cachedInputTokens
            sum.callsWithoutTokens += row.total.callsWithoutTokens
            sum.ownKeyCalls += row.total.ownKeyCalls
            if let held = sum.ownKeyCents, let cents = row.total.ownKeyCents {
                sum.ownKeyCents = held + cents
            } else {
                sum.ownKeyCents = nil
            }
        }
    }
}

extension RunUsage.Row {
    fileprivate init(_ json: RunJSON) {
        role = json["role"].string ?? "other"
        model = json["model"].string
        var total = RunUsage.Total()
        total.chargedCents = json["charged_cents"].decimal ?? 0
        total.calls = json["calls"].int ?? 0
        total.inputTokens = json["input_tokens"].int ?? 0
        total.outputTokens = json["output_tokens"].int ?? 0
        total.cachedInputTokens = json["cached_input_tokens"].int ?? 0
        total.callsWithoutTokens = json["calls_without_usage"].int ?? 0
        if json["billing"].string == "own_key" {
            total.ownKeyCalls = total.calls
            total.ownKeyCents = json["own_key_cost_cents"].decimal
        }
        self.total = total
    }
}
