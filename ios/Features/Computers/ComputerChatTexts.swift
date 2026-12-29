import Foundation
import SkynetCore

// Keys of the text catalog for a computer chat.

extension ComputerChatMode {
    var textKey: String {
        switch self {
        case .supervised: "mobile.computer_chat.mode.supervised"
        case .autoAcceptEdits: "mobile.computer_chat.mode.auto_accept_edits"
        case .auto: "mobile.computer_chat.mode.auto"
        case .fullAccess: "mobile.computer_chat.mode.full_access"
        }
    }

    /// What the mode does. Supervised needs no mark.
    var effectKey: String? { self == .supervised ? nil : textKey + ".effect" }
}

extension ComputerChatObstacle {
    /// What a closed composer says. The connection notice explains the other cases.
    var textKey: String? {
        switch self {
        case .notConnected, .loading: nil
        case .modeAboveLimit: "mobile.computer_chat.closed.mode"
        case .noConsent: "mobile.computers.error.no_consent"
        }
    }
}

extension ComputerChatNotice {
    var textKey: String {
        switch self {
        case .notConfirmed: "mobile.computer_chat.notice.not_confirmed"
        case .noPasscode: "mobile.computers.locked.no_passcode"
        case .chatChanged: "mobile.computer_chat.notice.chat_changed"
        case .requestClosed: "mobile.computer_chat.notice.request_closed"
        case .answered: "mobile.computer_chat.notice.answered"
        case .alreadyRead: "mobile.computer_chat.notice.already_read"
        case .tooLong: "mobile.computer_chat.notice.too_long"
        case .filesMissing: "mobile.computer_chat.notice.files_missing"
        case .noImages: "mobile.computer_chat.notice.no_images"
        case .filesOfOtherPhone: "mobile.computer_chat.notice.files_of_other_phone"
        case .failed(let failure): failure.textKey
        }
    }
}

extension ComputerChatApproval.Kind {
    var textKey: String { "mobile.computer_chat.approval.kind.\(rawValue)" }
}

extension ComputerChatQuestion.Item {
    /// The page that the link opens. Nothing when a part of the link is hidden or it is not a web page.
    var page: URL? {
        guard !ComputerText.hasMarks(link), let url = URL(string: link), url.scheme?.lowercased() == "https",
            url.host()?.isEmpty == false
        else { return nil }
        return url
    }
}

extension ComputerChatApproval {
    static let maxShownBytes = 32 * 1024

    /// The complete command with visible marks. Nothing when it is too large to show in full:
    /// then the phone cannot approve it.
    var shownCommand: String? {
        guard let command else { return nil }
        let size = ([command] + explanations + choices).reduce(0) { $0 + $1.utf8.count }
        guard size <= Self.maxShownBytes else { return nil }
        let text = ComputerText.command(command)
        return text.utf8.count <= Self.maxShownBytes ? text : nil
    }

    /// What the computer says about the request, next to the command.
    var explanations: [String] { [title, detail, reason, sessionWarning].filter { !$0.isEmpty } }

    var hasHiddenCharacters: Bool {
        ComputerText.hasMarks(command ?? "") || explanations.contains { ComputerText.hasMarks(sentence: $0) }
            || choices.contains { ComputerText.hasMarks(name: $0) }
    }
}

extension ComputerPanel {
    var textKey: String { "mobile.computer_chat.panel.\(rawValue)" }
}
