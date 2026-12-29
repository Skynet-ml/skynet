import SkynetCore

/// Why a command did not work, or why the phone does not offer it.
enum ComputerControlsProblem: String, CaseIterable, Equatable {
    case notSent = "not_sent"
    case answerLost = "answer_lost"
    case offline
    case notConfirmed = "not_confirmed"
    case noPasscode = "no_passcode"
    case noConsent = "no_consent"
    case notAllowed = "not_allowed"
    /// The last load failed, so the phone does not know what the person would change.
    case oldState = "old_state"
    /// The chat changed while the person looked at the question.
    case changed
    case modeAboveLimit = "mode_above_limit"
    case fullAccessOff = "full_access_off"
    case notSupported = "not_supported"
    case modelGone = "model_gone"
    case oldPlan = "old_plan"
    case planTooLong = "plan_too_long"
    case busy
    case sessionOff = "session_off"
    case notOffered = "not_offered"
    case notWaiting = "not_waiting"
    case notSaved = "not_saved"
    /// The command goes only through our server, and there is no way to it.
    case noServer = "no_server"
    case serverNeeded = "server_needed"
    case other

    /// An error that the phone does not know can come after the work, so it is a lost answer.
    init(_ error: any Error) {
        switch error as? ComputerControlsError {
        case .notSent: self = .notSent
        case .answerLost, nil: self = .answerLost
        case .refused(let code):
            self =
                switch code {
                case "not_allowed": .notAllowed
                case "no_consent": .noConsent
                case "mode_above_limit": .modeAboveLimit
                case "full_access_off": .fullAccessOff
                case "effort_not_supported", "fast_not_supported", "mode_not_supported", "plan_not_supported":
                    .notSupported
                case "model_not_found": .modelGone
                case "old_plan": .oldPlan
                case "plan_too_long": .planTooLong
                case "busy": .busy
                case "session_off": .sessionOff
                case "not_offered": .notOffered
                case "not_waiting": .notWaiting
                case "request_changed": .changed
                case "not_saved": .notSaved
                case RoutedRelay.consentReason: .noServer
                case RoutedRelay.serverNeededCode: .serverNeeded
                default: .other
                }
        }
    }

    init(confirming error: any Error) {
        if case ComputerControlsConfirmError.noPasscode = error { self = .noPasscode } else { self = .notConfirmed }
    }

    var textKey: String {
        switch self {
        case .noServer: Self.serverKey(reason: RoutedRelay.consentReason)
        case .serverNeeded: Self.serverKey(reason: "")
        default: "mobile.computer_controls.problem.\(rawValue)"
        }
    }

    private static func serverKey(reason: String) -> String {
        RelayFailure.refused(code: RoutedRelay.serverNeededCode, reason: reason).textKey
    }
}

// Keys of the text catalog.

extension ComputerChatMode {
    /// What the mode does, in plain words. The person reads it before a change, so each mode has one.
    var controlsEffectKey: String { "mobile.computer_controls.mode.\(rawValue).effect" }
}

extension ComputerChatApproval {
    /// Names what the session allows. Nothing when the request does not offer it.
    var reachKey: String? {
        switch sessionReach {
        case .action: "mobile.computer_controls.session.reach.action"
        case .kind: "mobile.computer_controls.session.reach.\(kind.rawValue)"
        case nil: nil
        }
    }
}

enum ComputerControlEffort {
    /// Nothing for a level that this app does not know. The app then shows the word of the computer.
    static func textKey(_ level: String) -> String? {
        ["none", "minimal", "low", "medium", "high", "xhigh", "max"].contains(level)
            ? "mobile.computer_controls.effort.\(level)" : nil
    }
}
