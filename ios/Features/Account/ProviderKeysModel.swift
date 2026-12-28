import Observation
import SkynetCore

/// The provider keys on the screen. `ProviderKeysFlow` makes each decision.
@MainActor @Observable
final class ProviderKeysModel {
    private(set) var state = ProviderKeysState()
    @ObservationIgnored let flow: ProviderKeysFlow

    init(client: SignedInClient) {
        flow = ProviderKeysFlow(client: client)
        flow.onChange = { [weak self] in self?.state = $0 }
    }
}

extension ProviderKey.State {
    var textKey: String {
        switch self {
        case .works: "mobile.provider_keys.state.works"
        case .notChecked: "mobile.provider_keys.state.not_checked"
        case .failed: "mobile.provider_keys.state.failed"
        case .off: "mobile.provider_keys.state.off"
        }
    }
}
