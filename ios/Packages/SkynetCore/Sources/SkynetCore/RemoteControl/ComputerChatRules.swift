/// Why the phone cannot do something in a chat now.
public enum ComputerChatObstacle: Equatable, Sendable {
    case notConnected
    /// The phone does not have the present state of the chat.
    case loading
    /// The chat runs in a wider mode than the limit of the computer.
    case modeAboveLimit
    case noConsent
}

/// What the person must do before a command goes out.
public enum ComputerChatConfirmation: Equatable, Sendable {
    case none
    /// The command key must be open. This asks only when the last answer is too old.
    case openKey
    /// Face ID or the passcode, each time.
    case askAgain
}

extension ComputerChatAction {
    /// True when the action starts or continues work of the agent.
    public var startsWork: Bool {
        switch self {
        case .send, .steer, .queue, .resumeQueue, .compact, .approve, .answer, .skip: true
        case .takeBack, .stop, .deny: false
        }
    }

    public func confirmation(in mode: ComputerChatMode) -> ComputerChatConfirmation {
        switch self {
        case .stop, .deny: .none
        case .approve, .resumeQueue: .askAgain
        case .send, .steer, .queue, .answer, .skip: mode == .supervised ? .openKey : .askAgain
        case .takeBack, .compact: .openKey
        }
    }
}

/// What the phone knows when it decides if an action is open.
public struct ComputerChatAccess: Equatable, Sendable {
    public var isConnected: Bool
    /// Nothing while the chat or the limits load.
    public var mode: ComputerChatMode?
    public var limit: ComputerChatMode?
    public var hasConsent: Bool

    public init(isConnected: Bool, mode: ComputerChatMode?, limit: ComputerChatMode?, hasConsent: Bool) {
        self.isConnected = isConnected
        self.mode = mode
        self.limit = limit
        self.hasConsent = hasConsent
    }

    public func obstacle(startsWork: Bool) -> ComputerChatObstacle? {
        if !isConnected { return .notConnected }
        if !startsWork { return nil }
        guard let mode, let limit else { return .loading }
        if mode > limit { return .modeAboveLimit }
        return hasConsent ? nil : .noConsent
    }
}
