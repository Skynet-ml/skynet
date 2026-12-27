import Observation
import SkynetCore

/// The short sentence before the system prompt. The chat and run screens call `reached`.
@MainActor @Observable final class PushPromptModel {
    private(set) var isShown = false
    @ObservationIgnored private let permission: PushPermission

    init(permission: PushPermission) {
        self.permission = permission
    }

    func reached(_ moment: PushPermission.Moment) async {
        if await permission.shouldExplain(at: moment) { isShown = true }
    }

    func answer(accepted: Bool) async {
        isShown = false
        await permission.answer(accepted: accepted)
    }

    /// The sheet went away. After an answer there is nothing left to do.
    func closed() async {
        guard isShown else { return }
        isShown = false
        await permission.dismissed()
    }
}
