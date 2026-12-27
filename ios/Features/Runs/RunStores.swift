import Observation
import SkynetCore

/// Lets SwiftUI follow a `RunListModel`.
@MainActor @Observable
final class RunListStore {
    private(set) var state: RunListModel.State
    @ObservationIgnored let model: RunListModel

    init(_ model: RunListModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}

/// Lets SwiftUI follow a `RunDetailModel`.
@MainActor @Observable
final class RunDetailStore {
    private(set) var state: RunDetailModel.State
    @ObservationIgnored let model: RunDetailModel

    init(_ model: RunDetailModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}
