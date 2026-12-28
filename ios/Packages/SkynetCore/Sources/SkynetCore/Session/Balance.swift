import Foundation

/// The spendable balance, from the answer of `GET /billing/wallet`.
public enum BalanceState: Equatable, Sendable, Decodable {
    /// There is no answer yet, or the read failed. Show no number and no "empty" text.
    case unknown
    case empty
    /// The balance in US dollars.
    case available(Decimal)

    private enum CodingKeys: String, CodingKey { case balanceCents = "balance_cents" }

    /// The number to show, or nil when it is unknown.
    public var amount: Decimal? {
        switch self {
        case .unknown: nil
        case .empty: 0
        case .available(let amount): amount
        }
    }

    public init(cents: Int) {
        self = cents > 0 ? .available(Decimal(cents) / 100) : .empty
    }

    public init(from decoder: any Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        self.init(cents: try values.decode(Int.self, forKey: .balanceCents))
    }
}

/// The fact that the app states for a money error. The raw value is the string key.
/// The server's text can ask for a payment, which the app must not show.
public enum MoneyNotice: String, CaseIterable, Sendable {
    case balanceTooLow = "mobile.money.balance_too_low"
    case limitReached = "mobile.money.limit_reached"
    case limitTooLow = "mobile.money.limit_too_low"
    /// The balance or the spending limit: the server does not say which one.
    case notCovered = "mobile.money.not_covered"

    /// Returns nil when the error is not about money.
    /// - Parameter status: The HTTP status, or nil for an error inside a stream.
    public init?(code: String?, status: Int? = nil) {
        switch code {
        case "billing.insufficient_funds", "continuous.paused_funds",
            "submit.preflight.no_funds", "submit.preflight.no_funds_more", "submit.preflight.no_funds_preview",
            "submit.preflight.no_wallet", "submit.preflight.cannot_fund":
            self = .balanceTooLow
        case "artifacts.bridge.cap_reached", "artifacts.runtime.cap_reached", "submit.preflight.budget_exhausted":
            self = .limitReached
        case "budget.invalid" where status == 503:
            // The server lost the budget. The limit of the person is not the cause.
            return nil
        case "budget.below_minimum", "budget.invalid", "optimization.resume_budget_projected",
            "submit.preflight.budget_setup", "submit.preflight.budget_limit", "submit.preflight.budget_sandboxes":
            self = .limitTooLow
        case "budget.insufficient", "artifacts.bridge.budget_needed", "artifacts.runtime.budget_needed":
            self = .notCovered
        default:
            // A later server can add a code that this version does not know.
            guard status == 402 else { return nil }
            self = .notCovered
        }
    }
}
