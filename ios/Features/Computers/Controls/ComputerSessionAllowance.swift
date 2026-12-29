import Observation
import SkynetCore

/// "Allow for this session" of the approval cards of one chat.
///
/// The first tap asks and names what the session allows. The second tap asks with Face ID and sends.
@MainActor
@Observable
final class ComputerSessionAllowance {
    struct Failure: Equatable {
        let request: ComputerChatApproval
        let problem: ComputerControlsProblem
    }

    /// The request that the person must confirm.
    private(set) var asked: ComputerChatApproval?
    /// The request with a command on its way.
    private(set) var sending: ComputerChatApproval?
    /// It keeps the request, because the card can go away before the person reads the reason.
    private(set) var failure: Failure?

    @ObservationIgnored private let computer: any ComputerControlling
    @ObservationIgnored private let confirming: any ComputerControlsConfirming

    init(computer: any ComputerControlling, confirming: any ComputerControlsConfirming) {
        self.computer = computer
        self.confirming = confirming
    }

    /// The card shows the button only when this is true.
    func isOffered(_ request: ComputerChatApproval) -> Bool {
        // As for "Approve once", the person must see the complete command.
        sending == nil && request.sessionReach != nil && request.shownCommand != nil && obstacle(request) == nil
    }

    /// The first tap. It sends nothing.
    func ask(_ request: ComputerChatApproval) {
        guard isOffered(request) else { return }
        failure = nil
        asked = request
    }

    func cancel() { asked = nil }

    func closeFailure() { failure = nil }

    /// The second tap. `request` is the one on the screen.
    func confirm(_ request: ComputerChatApproval) async {
        guard sending == nil, request == asked else { return }
        asked = nil
        sending = request
        failure = await send(request).map { Failure(request: request, problem: $0) }
        sending = nil
    }

    private func send(_ request: ComputerChatApproval) async -> ComputerControlsProblem? {
        if let obstacle = obstacle(request) { return obstacle }
        do {
            try await confirming.confirm(.askAgain)
        } catch {
            return ComputerControlsProblem(confirming: error)
        }
        // The request, the switch and the limits can change while the person looks at the question.
        if let obstacle = obstacle(request) { return obstacle }
        do {
            try await computer.allowForSession(request)
            return nil
        } catch {
            return ComputerControlsProblem(error)
        }
    }

    private func obstacle(_ request: ComputerChatApproval) -> ComputerControlsProblem? {
        guard let access = computer.access else { return .notAllowed }
        if !access.isConnected { return .offline }
        if !access.hasConsent { return .noConsent }
        if !access.allowsSessionApproval { return .sessionOff }
        return computer.isWaiting(request) ? nil : .notWaiting
    }
}
