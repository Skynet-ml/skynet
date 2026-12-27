/// Why a computer cannot be used now. Each case has its own text on the screen.
public enum RelayFailure: Error, Equatable, Sendable {
    public enum Side: Sendable { case phone, computer }

    /// The phone has no connection to the route, or the server cannot pass messages now.
    case unreachable
    /// The computer is not connected.
    case offline
    /// The pairing of this phone was removed.
    case removed
    /// The account has no AI consent, and the command needs it.
    case noConsent
    case limit
    /// The two sides have no common version. The value is the older side.
    case updateNeeded(Side)
    /// A key of the computer is not the paired key. Nothing may be sent.
    case keyChanged
    /// The server or the computer refused one command, with this code.
    case refused(code: String)
    /// The command left the phone and no answer came. The computer may have done the work.
    case answerLost
    /// A signature is wrong, or a batch is missing, repeated or out of order.
    case badEvent
    /// The route no longer has the content after the last event id.
    case eventExpired
    /// The computer uses another session now.
    case sessionEnded

    init(_ error: any Error) {
        self = error as? RelayFailure ?? .unreachable
    }

    /// True when a new try cannot help until the person acts.
    public var isFinal: Bool {
        switch self {
        case .removed, .updateNeeded, .keyChanged: true
        default: false
        }
    }

    /// True when the connection is good and only this command was refused.
    var isRefusal: Bool {
        switch self {
        case .refused, .noConsent: true
        default: false
        }
    }
}
