import Observation
import SkynetCore

/// Lets SwiftUI follow a `RunListModel`.
@MainActor @Observable
final class RunListStore {
    private(set) var state: RunListModel.State
    @ObservationIgnored let model: RunListModel

    /// - Parameter consent: Asks before a resume. Nil asks nothing.
    init(_ model: RunListModel, consent: AIConsentPrompt? = nil) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
        if let consent { model.requireConsent = { await consent.requireConsent(wasRefused: $0) } }
    }
}

/// Lets SwiftUI follow a `RunDetailModel`.
@MainActor @Observable
final class RunDetailStore {
    private(set) var state: RunDetailModel.State
    @ObservationIgnored let model: RunDetailModel

    /// - Parameter consent: Asks before a resume. Nil asks nothing.
    init(_ model: RunDetailModel, consent: AIConsentPrompt? = nil) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
        if let consent { model.requireConsent = { await consent.requireConsent(wasRefused: $0) } }
    }
}
