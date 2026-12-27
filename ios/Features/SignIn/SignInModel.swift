import Observation
import SkynetCore

/// The sign-in screen: what the person typed and where the flow is.
@MainActor @Observable
final class SignInModel {
    var email = ""
    private(set) var state = SignInState()
    private(set) var isWorking = false

    private let flow: SignInFlow

    init(flow: SignInFlow) {
        self.flow = flow
    }

    func submitEmail() async { await run { await $0.submitEmail(self.email) } }
    func resendCode() async { await run { await $0.resendCode() } }
    func changeEmail() async { await run { await $0.changeEmail() } }
    func submitCode(_ code: String) async { await run { await $0.submitCode(code) } }
    func submitSecondFactor(_ factor: SecondFactor) async { await run { await $0.submitSecondFactor(factor) } }

    private func run(_ step: (SignInFlow) async -> SignInState) async {
        guard !isWorking else { return }
        isWorking = true
        state = await step(flow)
        isWorking = false
    }
}

extension SignInFailure {
    var textKey: String {
        switch self {
        case .invalidEmail: "mobile.signin.error.invalid_email"
        case .invalidCode, .invalidSecondFactor: "mobile.signin.error.invalid_code"
        case .tooManyRequests: "errors.rate_limit"
        case .emailUnavailable: "mobile.signin.error.email_unavailable"
        case .signUpsClosed: "mobile.signin.error.signups_closed"
        case .monthlyCapacityReached: "mobile.signin.error.monthly_capacity"
        case .offline: "errors.network"
        case .interrupted: "mobile.signin.error.interrupted"
        case .other: "errors.server"
        }
    }
}
