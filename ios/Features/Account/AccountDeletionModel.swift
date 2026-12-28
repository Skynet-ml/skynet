import Observation
import SkynetCore

/// The screen that deletes the account.
@MainActor @Observable
final class AccountDeletionModel {
    let email: String
    private(set) var state = AccountDeletionState()
    private(set) var isWorking = false

    private let flow: AccountDeletionFlow

    init(client: SignedInClient) {
        email = client.account.email
        flow = AccountDeletionFlow(client: client)
    }

    func sendCode() async { await run { await $0.sendCode() } }
    func submitCode(_ code: String) async { await run { await $0.submitCode(code) } }
    func submitSecondFactor(_ factor: SecondFactor) async { await run { await $0.submitSecondFactor(factor) } }

    private func run(_ step: (AccountDeletionFlow) async -> AccountDeletionState) async {
        guard !isWorking else { return }
        isWorking = true
        state = await step(flow)
        isWorking = false
    }
}

extension AccountDeletionState.Failure {
    var textKey: String {
        switch self {
        case .code(let failure): failure.textKey
        case .refused(let notice): notice.rawValue
        }
    }

    /// The person must stop the runs first, so the screen adds a link to the Runs tab.
    var opensRuns: Bool { self == .refused(.runsActive) }
}
