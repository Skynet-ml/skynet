import Foundation

/// Asks the person to allow the work of the AI, and tells if they allow it. `wasRefused` is true when the server
/// refused a control because the consent is missing, so an answer from before is out of date.
public typealias RunConsent = @MainActor (_ wasRefused: Bool) async -> Bool

enum RunControlOutcome {
    case sent
    /// The person did not allow the work of the AI.
    case notNow
    /// The run no longer accepts the control, so nothing was sent.
    case stateChanged
    case failed(RunFailure)
}

/// Does work that the person allowed. When the server still refuses it because the consent is missing, the person
/// reads the question again, and the work repeats one time.
///
/// - Returns: `nil` when the server refused the work and the person then did not allow it.
@MainActor
func repeatAfterConsent<Value: Sendable>(
    _ consent: RunConsent?, _ work: @MainActor () async throws -> Value
) async throws -> Value? {
    do {
        return try await work()
    } catch where RunSetupFailure(error).isConsentMissing {
        guard let consent else { throw error }
        return await consent(true) ? try await work() : nil
    }
}

extension RunsClient {
    /// Sends a control. A resume starts AI work, so it needs the consent first. When the server still refuses it
    /// because the consent is missing, the person reads the question again, and the resume repeats one time.
    ///
    /// - Parameter canSend: The run can change while the person reads the question, so this is read before each send.
    ///   It needs only the last known state. The server refuses the control when that state is old.
    @MainActor
    func send(
        _ control: RunControl, to id: String, consent: RunConsent?, canSend: () -> Bool
    ) async -> RunControlOutcome {
        let consent = control == .resume ? consent : nil
        var wasRefused = false
        while true {
            if let consent, await !consent(wasRefused) { return .notNow }
            guard canSend() else { return .stateChanged }
            do {
                try await send(control, to: id)
                return .sent
            } catch {
                let failure = RunFailure(error)
                guard consent != nil, !wasRefused, failure == .refused(status: 403, code: "ai_consent.required")
                else { return .failed(failure) }
                wasRefused = true
            }
        }
    }
}
