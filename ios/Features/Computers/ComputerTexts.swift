import SkynetCore

// Keys of the text catalog. Views show them; tests check them without a screen.

extension RelayFailure {
    var textKey: String {
        switch self {
        case .unreachable, .eventExpired, .sessionEnded: "mobile.computers.error.unreachable"
        case .offline: "mobile.computers.error.offline"
        case .removed: "mobile.computers.error.removed"
        case .noConsent: "mobile.computers.error.no_consent"
        case .limit: "mobile.computers.error.limit"
        case .updateNeeded(.phone): "mobile.computers.error.update_phone"
        case .updateNeeded(.computer): "mobile.computers.error.update_computer"
        case .keyChanged: "mobile.computers.error.key_changed"
        case .refused(RoutedRelay.serverNeededCode, RoutedRelay.consentReason):
            "mobile.computer_connection.error.consent_server"
        case .refused(RoutedRelay.serverNeededCode, _): RouteProblem.serverNeeded.textKey
        case .refused: "mobile.computers.error.refused"
        case .locked: "mobile.computers.error.locked"
        case .answerLost: "mobile.computers.error.answer_lost"
        case .badEvent: "mobile.computers.error.bad_event"
        }
    }
}

extension PairingFailure {
    var textKey: String {
        switch self {
        case .refused: "mobile.computers.pair.refused"
        case .expired: "mobile.computers.pair.expired"
        case .usedCode: "mobile.computers.pair.used_code"
        case .wrongCode: "mobile.computers.pair.wrong_code"
        case .digitsDiffer: "mobile.computers.pair.digits_differ"
        case .noPasscode: "mobile.computers.locked.no_passcode"
        case .notSaved: "mobile.computers.pair.not_saved"
        case .relay(.limit): "mobile.computers.pair.limit"
        case .relay(let failure): failure.textKey
        }
    }
}

extension ComputerChat.Mark {
    var textKey: String {
        switch self {
        case .working: "mobile.computers.mark.working"
        case .needsYou: "mobile.computers.mark.needs_you"
        case .done: "mobile.computers.mark.done"
        case .failed: "mobile.computers.mark.failed"
        }
    }
}

extension Computer.Platform {
    var textKey: String {
        switch self {
        case .mac: "mobile.computers.platform.mac"
        case .windows: "mobile.computers.platform.windows"
        }
    }
}
