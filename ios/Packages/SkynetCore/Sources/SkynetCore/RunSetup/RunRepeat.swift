import Foundation

/// Restart and copy of one run.
@MainActor
public final class RunRepeatModel {
    public enum Prompt: Sendable, Equatable {
        /// A restart deletes the old result, and it uses the balance again.
        case restart
        /// The chat already has a setup that the copy would replace.
        case replaceSetup
    }

    public enum Outcome: Sendable, Equatable {
        case restarted
        /// The copy is in this chat. The run setup opens at the review.
        case copied(conversationID: String)
    }

    public enum Problem: Sendable, Equatable {
        /// The run is in another state than the person saw.
        case stateChanged
        /// The server refuses a restart of a run with its own budget. A copy works.
        case restartNeedsCopy
        case cannotRestart
        case cannotCopy
        /// The run uses a part of the Mac app, which a phone may not put into a setup.
        case needsComputer
        /// The run has no chat of the person. A copy needs one, and only a paid message makes a chat for a phone.
        case needsChat
        /// No answer arrived, so the restart may have worked. Only the reloaded run tells.
        case unconfirmed
        case other(RunSetupProblem)
    }

    public struct State: Sendable, Equatable {
        public internal(set) var prompt: Prompt?
        public internal(set) var isBusy = false
        public internal(set) var problem: Problem?
        public internal(set) var outcome: Outcome?
    }

    public private(set) var state = State() {
        didSet { onChange?(state) }
    }
    public var onChange: ((State) -> Void)?
    /// A restart and a copy start AI work. `nil` asks nothing, and the server then decides.
    public var requireConsent: RunConsent?

    public let runID: String
    private let client: RunSetupClient
    private var conversationID: String?

    public init(runID: String, connection: any RunSetupConnection) {
        self.runID = runID
        client = RunSetupClient(connection: connection)
    }

    /// The server restarts only a run in one of these states.
    public nonisolated static func canRestart(_ status: RunStatus) -> Bool {
        status == .failed || status == .cancelled
    }

    public func askRestart() {
        guard !state.isBusy else { return }
        state.problem = nil
        state.outcome = nil
        state.prompt = .restart
    }

    public func dismissPrompt() {
        state.prompt = nil
    }

    public func dismissProblem() {
        state.problem = nil
    }

    /// - Parameter prompt: What the dialog showed. SwiftUI can clear the state before it calls this.
    public func confirm(_ prompt: Prompt) async {
        guard !state.isBusy else { return }
        state.prompt = nil
        switch prompt {
        case .restart: await restart()
        case .replaceSetup: await copy(replace: true)
        }
    }

    /// Copies into the run's own setup chat.
    public func copy() async {
        guard !state.isBusy else { return }
        conversationID = nil
        await copy(replace: false)
    }

    private func restart() async {
        // Busy also during the question, so that a second tap asks and sends nothing.
        state.isBusy = true
        defer { state.isBusy = false }
        if let requireConsent, await !requireConsent(false) { return }
        do {
            let isSent: Void? = try await repeatAfterConsent(requireConsent) { try await client.restart(runID) }
            if isSent != nil { state.outcome = .restarted }
        } catch {
            state.problem = Self.restartProblem(RunSetupFailure(error))
        }
    }

    private static func restartProblem(_ failure: RunSetupFailure) -> Problem {
        guard !failure.leavesResultOpen, case .refused(_, let code) = failure else { return .unconfirmed }
        switch code {
        case "optimization.cannot_resubmit_payload": return .restartNeedsCopy
        case "optimization.retry_wrong_status": return .stateChanged
        case "optimization.restart_target_retired", "optimization.retry_no_payload": return .cannotRestart
        default: return .other(RunSetupProblem(failure))
        }
    }

    private func copy(replace: Bool) async {
        state.isBusy = true
        defer { state.isBusy = false }
        if let requireConsent, await !requireConsent(false) { return }
        state.problem = nil
        state.outcome = nil
        do {
            let id: String
            if let conversationID {
                id = conversationID
            } else {
                do {
                    id = try await client.chatID(ofRun: runID)
                } catch where RunSetupFailure(error).isNotFound {
                    state.problem = .needsChat
                    return
                }
                conversationID = id
            }
            let code: String?
            do {
                let answer: String?? = try await repeatAfterConsent(requireConsent) {
                    try await client.copy(runID, into: id, replace: replace)
                }
                guard let answer else { return }
                code = answer
            } catch RunSetupFailure.refused(status: 403, code: "auth.phone_route_not_allowed") {
                state.problem = .needsComputer
                return
            }
            switch code {
            case nil: state.outcome = .copied(conversationID: id)
            case "setup_in_progress": state.prompt = .replaceSetup
            case "chat_not_found": state.problem = .needsChat
            case "clone_not_found": state.problem = .cannotCopy
            case "storage_full", "setup_too_large": state.problem = .other(.storageFull)
            case .some: state.problem = .other(.other(status: nil))
            }
        } catch {
            state.problem = .other(RunSetupProblem(RunSetupFailure(error)))
        }
    }
}
