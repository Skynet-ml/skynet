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
}
