import SkynetCore

/// Why the person cannot start a chat on the computer now.
enum ComputerNewChatObstacle: Equatable {
    case locked, notConnected, notLoaded, noConsent, noFolders, noText
    case missing(ComputerNewChatPart)
    /// The computer did not list all its models yet, so nobody knows if the last choice is still there.
    case modelsIncomplete
    /// The answer to a start got lost, and the phone cannot ask now.
    case startUnknown
}

/// The result of the last start that the person must know.
enum ComputerNewChatProblem: Equatable {
    /// The person did not confirm with Face ID, so nothing was sent.
    case notConfirmed
    case noPasscode
    /// A choice changed during the question for Face ID, so nothing was sent.
    case changed
    /// The answer got lost, and the computer says that no chat started.
    case notStarted
    /// The phone lost the computer during the start.
    case startUnknown
    /// The start with the lost answer has a chat, and the text on the screen is a newer one.
    case startedBefore
    /// The start with the lost answer has a chat with the choices of that time. The new choices started nothing.
    case startedEarlier(chatID: String, text: String)
    /// The text has one chat, but nobody knows if it has the choices of an earlier start or the new ones.
    case startedUnsure(chatID: String, text: String)
    case folderGone, modelGone, signedOut, accountPaused, keyNotWorking, modeAboveLimit, noCredit
    case failed(RelayFailure)

    /// The chat that the person can open, and the text that started it.
    var earlierChat: (id: String, text: String)? {
        switch self {
        case .startedEarlier(let chatID, let text), .startedUnsure(let chatID, let text): (chatID, text)
        default: nil
        }
    }

    /// The reason of the computer for a refused start.
    init(code: String) {
        self =
            switch code {
            case "folder_not_allowed", "repository_not_allowed", "branch_not_found": .folderGone
            case "model_not_found": .modelGone
            case "cli_signed_out": .signedOut
            case "account_paused", "account_not_found": .accountPaused
            case "key_not_working": .keyNotWorking
            case "mode_above_limit", "full_access_off": .modeAboveLimit
            case "no_credit": .noCredit
            case "start_failed": .notStarted
            case RoutedRelay.consentReason:
                .failed(.refused(code: RoutedRelay.serverNeededCode, reason: RoutedRelay.consentReason))
            default: .failed(.refused(code: code))
            }
    }
}

// Keys of the text catalog.

extension ComputerNewChatObstacle {
    /// Nothing when the screen shows the reason in another place.
    var textKey: String? {
        switch self {
        case .noConsent: "mobile.computers.error.no_consent"
        case .startUnknown: ComputerNewChatProblem.startUnknown.textKey
        case .noFolders: "mobile.computer_new_chat.no_folders"
        case .missing(.account): "mobile.computer_new_chat.account.choose"
        case .missing(.branch): "mobile.computer_new_chat.branch.choose"
        case .missing(.model): "mobile.computer_new_chat.model.choose"
        case .missing(.mode): "mobile.computer_new_chat.mode.choose"
        case .missing: "mobile.computer_new_chat.folder.choose"
        case .modelsIncomplete: "mobile.computer_new_chat.models_incomplete"
        case .locked, .notConnected, .notLoaded, .noText: nil
        }
    }
}

extension ComputerNewChatProblem {
    var textKey: String {
        switch self {
        case .notConfirmed: "mobile.computer_new_chat.problem.not_confirmed"
        case .noPasscode: "mobile.computers.locked.no_passcode"
        case .changed: "mobile.computer_new_chat.problem.changed"
        case .notStarted: "mobile.computer_new_chat.problem.not_started"
        case .startUnknown: "mobile.computer_new_chat.problem.start_unknown"
        case .startedBefore: "mobile.computer_new_chat.problem.started_before"
        case .startedEarlier: "mobile.computer_new_chat.problem.started_earlier"
        case .startedUnsure: "mobile.computer_new_chat.problem.started_unsure"
        case .folderGone: "mobile.computer_new_chat.problem.folder_gone"
        case .modelGone: "mobile.computer_new_chat.problem.model_gone"
        case .signedOut: ComputerNewChatBlock.signedOut.textKey
        case .accountPaused: "mobile.computer_new_chat.problem.account_paused"
        case .keyNotWorking: ComputerNewChatBlock.keyNotWorking.textKey
        case .modeAboveLimit: "mobile.computer_new_chat.mode.above_limit"
        case .noCredit: "mobile.computer_new_chat.problem.no_credit"
        case .failed(let failure): failure.textKey
        }
    }
}

extension ComputerNewChatReport.Pause {
    var textKey: String {
        switch self {
        case .byPerson: "mobile.computer_new_chat.paused.by_person"
        case .limitReached(nil): "mobile.computer_new_chat.paused.limit"
        // It has the time as its value.
        case .limitReached: "mobile.computer_new_chat.paused.limit_until"
        case .unknown: "mobile.computer_new_chat.paused.unknown"
        }
    }
}

extension ComputerNewChatBlock {
    var textKey: String {
        switch self {
        case .off: "mobile.computer_new_chat.block.off"
        case .signedOut: "mobile.computer_new_chat.block.signed_out"
        case .paused(let pause): pause.textKey
        case .keyNotWorking: "mobile.computer_new_chat.block.key"
        case .modeAboveLimit: "mobile.computer_new_chat.mode.above_limit"
        }
    }
}

extension ComputerNewChatPart {
    var textKey: String { "mobile.computer_new_chat.\(rawValue)" }
}

extension ComputerNewChatModel {
    /// What to say about a choice that is gone. The text has the name of the choice as its value.
    func goneKey(_ part: ComputerNewChatPart) -> String {
        let isEmpty =
            switch part {
            case .folder: true
            case .branch: target.map { if case .repository(_, branch: nil) = $0 { true } else { false } } ?? true
            case .model: settings?.model == nil
            case .account: settings?.accountID == nil
            case .mode: settings?.mode == nil
            case .effort, .fast, .plan: false
            }
        return isEmpty ? "mobile.computer_new_chat.gone.choose" : "mobile.computer_new_chat.gone.default"
    }
}

enum ComputerNewChatEffort {
    /// Nothing for a level that this app does not know. The app then shows the word of the computer.
    static func textKey(_ level: String) -> String? {
        ["none", "minimal", "low", "medium", "high", "xhigh", "max"].contains(level)
            ? "mobile.computer_new_chat.effort.\(level)" : nil
    }
}
