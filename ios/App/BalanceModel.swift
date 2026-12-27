import Foundation
import Observation
import SkynetCore

/// The balance for all tabs.
@MainActor @Observable
final class BalanceModel {
    private(set) var state = BalanceState.unknown
    private(set) var failure: RequestFailure?

    private let client: SignedInClient

    init(client: SignedInClient) {
        self.client = client
    }

    func load() async {
        do {
            let response = try await client.send(.wallet)
            guard response.status == 200 else { throw RequestFailure(response) }
            state = try JSONDecoder().decode(BalanceState.self, from: response.body)
            failure = nil
        } catch {
            // A tab that closes cancels its load. That is not a failure.
            if Task.isCancelled { return }
            failure = RequestFailure(thrown: error)
        }
    }

    /// The number for the Account tab, or nil when there is none.
    func text(locale: Locale) -> String? {
        guard let amount = state.amount else { return nil }
        return amount.formatted(.currency(code: "USD").locale(locale))
    }
}
