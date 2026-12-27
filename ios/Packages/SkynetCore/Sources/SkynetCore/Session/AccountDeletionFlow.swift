import Foundation

public struct AccountDeletionState: Equatable, Sendable {
    public enum Step: Equatable, Sendable {
        /// Tells what the deletion removes. Nothing was sent yet.
        case explain
        case code
        case secondFactor
        case deleted
    }

    public enum Failure: Equatable, Sendable {
        case code(SignInFailure)
        case refused(AccountDeletionNotice)
    }

    public internal(set) var step = Step.explain
    public internal(set) var failure: Failure?

    public init() {}
}

/// Deletes the account after a fresh email code, and the second factor when the account has one.
public actor AccountDeletionFlow {
    private let client: SignedInClient
    private var emailCode = ""
    private var isWorking = false

    public private(set) var state = AccountDeletionState()

    public init(client: SignedInClient) {
        self.client = client
    }

    /// Sends the first code or a new one to the email of the account.
    public func sendCode() async -> AccountDeletionState {
        await work {
            do {
                let response = try await client.send(.startEmailSignIn(email: client.account.email))
                guard response.status == 200 else {
                    state.failure = .code(SignInFailure(ServerProblem(body: response.body)))
                    return
                }
                state.step = .code
            } catch {
                state.failure = .code(SignInFailure(thrown: error))
            }
        }
    }

    public func submitCode(_ code: String) async -> AccountDeletionState {
        await work {
            guard state.step == .code else { return }
            guard let digits = sixDigits(code) else {
                state.failure = .code(.invalidCode)
                return
            }
            emailCode = digits
            await delete(factor: nil)
        }
    }

    public func submitSecondFactor(_ factor: SecondFactor) async -> AccountDeletionState {
        await work {
            guard state.step == .secondFactor else { return }
            guard let factor = factor.normalized else {
                state.failure = .code(.invalidSecondFactor)
                return
            }
            await delete(factor: factor)
        }
    }

    private func work(_ step: () async -> Void) async -> AccountDeletionState {
        guard !isWorking else { return state }
        isWorking = true
        defer { isWorking = false }
        state.failure = nil
        await step()
        return state
    }

    private func delete(factor: SecondFactor?) async {
        // A lost answer can hide a finished deletion. The next call then ends the session by itself.
        let response: SessionResponse
        do {
            response = try await client.send(.deleteAccount(code: emailCode, factor: factor))
        } catch {
            state.failure = .code(SignInFailure(thrown: error))
            return
        }
        guard response.status != 200 else {
            state.step = .deleted
            await client.accountWasDeleted()
            return
        }
        let problem = ServerProblem(body: response.body)
        if problem.needsSecondFactor {
            state.step = .secondFactor
            return
        }
        switch SignInFailure(problem) {
        case .other:
            state.failure = .refused(AccountDeletionNotice(code: problem.code))
        case .invalidCode:
            state.step = .code
            state.failure = .code(.invalidCode)
        case let failure:
            state.failure = .code(failure)
        }
    }
}
