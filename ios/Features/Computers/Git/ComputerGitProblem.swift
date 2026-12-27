/// Why the computer did not do an action, or why the phone does not offer it.
enum ComputerGitProblem: CaseIterable, Equatable {
    case notSent
    case answerLost
    case notConfirmed
    case noPasscode
    case notAllowed
    case changed
    case defaultBranch
    case agentWorks
    case noSignIn
    case conflicts
    case notOnGitHub
    case privateFile
    case branchExists
    case notFastForward
    case other
    /// The last status did not load, so the phone does not know what the person would change.
    case oldStatus
    case noBranch
    case noRemote
    case notPushed
    case nothingToPush

    /// An error that the phone does not know can come after the work, so it is a lost answer.
    init(_ error: any Error) {
        self =
            switch error as? ComputerGitError {
            case .notSent: .notSent
            case .answerLost, nil: .answerLost
            case .locked(.cancelled): .notConfirmed
            case .locked(.noPasscode): .noPasscode
            case .refused(.notAllowed): .notAllowed
            case .refused(.changed): .changed
            case .refused(.defaultBranch): .defaultBranch
            case .refused(.agentWorks): .agentWorks
            case .refused(.noSignIn): .noSignIn
            case .refused(.conflicts): .conflicts
            case .refused(.notOnGitHub): .notOnGitHub
            case .refused(.privateFile): .privateFile
            case .refused(.branchExists): .branchExists
            case .refused(.notFastForward): .notFastForward
            case .refused(.other): .other
            }
    }
}
