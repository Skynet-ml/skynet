import Foundation

public enum SecondFactor: Equatable, Sendable {
    case authenticator(String)
    case recovery(String)

    /// The factor as the server wants it, or nil when it cannot be right.
    var normalized: SecondFactor? {
        switch self {
        case .authenticator(let code):
            return sixDigits(code).map(SecondFactor.authenticator)
        case .recovery(let code):
            let code = code.trimmingCharacters(in: .whitespacesAndNewlines)
            return code.isEmpty ? nil : .recovery(code)
        }
    }
}

/// Keeps only the digits, and changes the digits of other scripts, such as Arabic, to ASCII.
func sixDigits(_ text: String) -> String? {
    let digits = text.compactMap(\.wholeNumberValue).filter { $0 < 10 }.map(String.init).joined()
    return digits.count == 6 ? digits : nil
}

public enum SignInFailure: Equatable, Sendable {
    case invalidEmail
    case invalidCode
    case invalidSecondFactor
    case tooManyRequests(retryAfter: Int?)
    case emailUnavailable
    case signUpsClosed
    case monthlyCapacityReached
    /// No answer arrived.
    case offline
    /// The code is used up, but the sign-in did not finish. The person needs a new code.
    case interrupted
    case other

    init(thrown error: any Error) {
        self = RequestFailure(thrown: error) == .offline ? .offline : .other
    }

    init(_ problem: ServerProblem) {
        switch problem.code {
        case "accounts.invalid_email": self = .invalidEmail
        case "desktop.invalid_code", "accounts.invalid_verification_code": self = .invalidCode
        case "accounts.invalid_second_factor": self = .invalidSecondFactor
        case "rate_limit.exceeded": self = .tooManyRequests(retryAfter: problem.retryAfter)
        case "desktop.email_unavailable", "accounts.email_send_failed": self = .emailUnavailable
        case "accounts.signups_closed": self = .signUpsClosed
        case "accounts.monthly_capacity_reached": self = .monthlyCapacityReached
        default: self = .other
        }
    }
}

extension ServerProblem {
    var needsSecondFactor: Bool {
        code == "desktop.two_factor_required" || code == "accounts.two_factor_required"
    }
}

public struct SignInState: Equatable, Sendable {
    public enum Step: Equatable, Sendable {
        case email
        case code
        case secondFactor
        case signedIn
    }

    public internal(set) var step = Step.email
    public internal(set) var email = ""
    public internal(set) var failure: SignInFailure?

    public init() {}
}

/// Signs in with an email code. The same steps create a new account: the server does not say which one
/// it is, so the email step must always show the terms and the privacy policy.
public actor SignInFlow {
    private let transport: any SessionTransport
    private let session: PhoneSession
    private let client: PhoneClient
    private let challenge: @Sendable (String) -> String

    public private(set) var state = SignInState()
    /// The server spends the emailed code only when the whole sign-in succeeds, so the second factor sends it again.
    private var emailCode = ""
    private var isWorking = false

    init(
        transport: any SessionTransport,
        session: PhoneSession,
        client: PhoneClient,
        challenge: @escaping @Sendable (String) -> String
    ) {
        self.transport = transport
        self.session = session
        self.client = client
        self.challenge = challenge
    }

    #if canImport(CryptoKit)
    public init(transport: any SessionTransport, session: PhoneSession, client: PhoneClient) {
        self.init(transport: transport, session: session, client: client, challenge: PKCE.challenge)
    }
    #endif

    public func submitEmail(_ email: String) async -> SignInState {
        await work {
            state.email = email.trimmingCharacters(in: .whitespacesAndNewlines)
            await sendCode()
        }
    }

    public func resendCode() async -> SignInState {
        await work { await sendCode() }
    }

    public func submitCode(_ code: String) async -> SignInState {
        await work {
            guard state.step == .code else { return }
            guard let digits = sixDigits(code) else {
                state.failure = .invalidCode
                return
            }
            emailCode = digits
            await verify(factor: nil)
        }
    }

    public func submitSecondFactor(_ factor: SecondFactor) async -> SignInState {
        await work {
            guard state.step == .secondFactor else { return }
            guard let factor = factor.normalized else {
                state.failure = .invalidSecondFactor
                return
            }
            await verify(factor: factor)
        }
    }

    /// Goes back to the email step and keeps the typed email.
    public func changeEmail() async -> SignInState {
        await work { state.step = .email }
    }

    /// Runs one step at a time, so a double tap cannot send a code twice.
    private func work(_ step: () async -> Void) async -> SignInState {
        guard !isWorking else { return state }
        isWorking = true
        defer { isWorking = false }
        state.failure = nil
        await step()
        return state
    }

    private func sendCode() async {
        guard let response = try? await transport.send(.startEmailSignIn(email: state.email)) else {
            state.failure = .offline
            return
        }
        guard response.status == 200 else {
            state.failure = SignInFailure(ServerProblem(body: response.body))
            return
        }
        state.step = .code
    }

    private func verify(factor: SecondFactor?) async {
        let verifier = PKCE.verifier()
        let request = SessionRequest.verifyEmail(
            email: state.email, code: emailCode, factor: factor, challenge: challenge(verifier), client: client)
        guard let response = try? await transport.send(request) else {
            state.failure = .offline
            return
        }
        guard response.status == 200 else {
            let problem = ServerProblem(body: response.body)
            if problem.needsSecondFactor {
                state.step = .secondFactor
                return
            }
            let failure = SignInFailure(problem)
            // The emailed code can expire while the person opens the authenticator app.
            if failure == .invalidCode { state.step = .code }
            state.failure = failure
            return
        }
        do {
            let link = try JSONDecoder().decode(LinkCode.self, from: response.body)
            let answer = try await transport.send(.exchange(code: link.code, verifier: verifier, client: client))
            guard answer.status == 200 else { throw SessionError.server(status: answer.status, code: nil) }
            try await session.begin(JSONDecoder().decode(LinkTokens.self, from: answer.body))
            state.step = .signedIn
        } catch {
            // Do not send the link code again: the server reads a second use as theft and revokes the link.
            state.step = .email
            state.failure = .interrupted
        }
        emailCode = ""
    }
}
