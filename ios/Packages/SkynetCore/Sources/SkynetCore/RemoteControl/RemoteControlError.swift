/// A refused step. The raw value is the same string in Python and in Swift.
public enum RemoteControlError: String, Error, Sendable, CaseIterable {
    case malformed
    case tooLarge = "too_large"
    case badCode = "bad_code"
    case badKey = "bad_key"
    case badMAC = "bad_mac"
    case badCommitment = "bad_commitment"
    case badSignature = "bad_signature"
    case badMessage = "bad_message"
    case wrongAccount = "wrong_account"
    case wrongComputer = "wrong_computer"
    case wrongPhone = "wrong_phone"
    case wrongSession = "wrong_session"
    case wrongState = "wrong_state"
    case reusedKey = "reused_key"
    case replayed
    case refused
    case digitsNotConfirmed = "digits_not_confirmed"
    case expired
    case closed
    case sessionFull = "session_full"
    case updatePhone = "update_phone"
    case updateComputer = "update_computer"
    case used
    case tooManyTries = "too_many_tries"
    case removed
    case unknownCommand = "unknown_command"
    case wrongKey = "wrong_key"
    case badExpiry = "bad_expiry"
    case commandChanged = "command_changed"
    case inProgress = "in_progress"
    case resultUnknown = "result_unknown"
    case requestChanged = "request_changed"
    case notWaiting = "not_waiting"
    case tooLargeToShow = "too_large_to_show"
    case eventsMissing = "events_missing"
    case notAllowed = "not_allowed"
    case notSupported = "not_supported"
    case serverNeeded = "server_needed"
    case notFound = "not_found"
    case failed
}
