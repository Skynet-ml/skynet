/// Why the computer or the phone did not do something.
enum ComputerTerminalProblem: CaseIterable, Equatable {
    case notSent
    case answerLost
    case notConfirmed
    case noPasscode
    case notAllowed
    case tooMany
    case gone
    case tooFast
    case busy
    case otherShell
    case other
    /// The computer did not take the last input, because the person must open the terminal again.
    case inputRefused
    /// The positions of the output do not fit, also after a reload.
    case badOutput
    /// A program tried to set the clipboard.
    case copyRefused
    case linkRefused

    /// The command did not do its work, and the computer or the phone said so.
    var isCertain: Bool { self != .answerLost }

    /// An error that the phone does not know can come after the work, so it is a lost answer.
    init(_ error: any Error) {
        self =
            switch error {
            case UnlockFailure.noPasscode: .noPasscode
            case UnlockFailure.cancelled: .notConfirmed
            case ComputerTerminalError.notSent: .notSent
            case ComputerTerminalError.refused(let refusal):
                switch refusal {
                case .notAllowed: .notAllowed
                case .needsOpen: .inputRefused
                case .tooMany: .tooMany
                case .gone: .gone
                case .tooFast: .tooFast
                case .busy: .busy
                case .otherShell: .otherShell
                case .other: .other
                }
            default: .answerLost
            }
    }
}
