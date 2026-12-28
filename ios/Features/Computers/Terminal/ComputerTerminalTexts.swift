// Keys of the text catalog.

extension ComputerTerminalProblem {
    var textKey: String {
        switch self {
        case .notSent: "mobile.computer_terminal.problem.not_sent"
        case .answerLost: "mobile.computers.error.answer_lost"
        case .notConfirmed: "mobile.computer_terminal.problem.not_confirmed"
        case .noPasscode: "mobile.computer_terminal.problem.no_passcode"
        case .notAllowed: "mobile.computer_terminal.problem.not_allowed"
        case .tooMany: "mobile.computer_terminal.problem.too_many"
        case .gone: "mobile.computer_terminal.end.other"
        case .tooFast: "mobile.computer_terminal.problem.too_fast"
        case .busy: "mobile.computer_terminal.problem.busy"
        case .otherShell: "mobile.computer_terminal.problem.other_shell"
        case .other: "mobile.computer_terminal.problem.other"
        case .inputRefused: "mobile.computer_terminal.problem.input_refused"
        case .badOutput: "mobile.computer_terminal.problem.bad_output"
        case .copyRefused: "mobile.computer_terminal.problem.copy_refused"
        case .linkRefused: "mobile.computer_terminal.problem.link_refused"
        }
    }
}

extension ComputerTerminalEnd {
    var textKey: String {
        switch self {
        case .shellExited: "mobile.computer_terminal.end.shell_exited"
        case .endedOnPhone: "mobile.computer_terminal.end.on_phone"
        case .endedOnComputer: "mobile.computer_terminal.end.on_computer"
        case .noInput: "mobile.computer_terminal.end.no_input"
        case .phoneRemoved: "mobile.computer_terminal.end.phone_removed"
        case .switchedOff: "mobile.computer_terminal.end.switched_off"
        case .appQuit: "mobile.computer_terminal.end.app_quit"
        case .other: "mobile.computer_terminal.end.other"
        }
    }
}

extension ComputerTerminal.Lock {
    var textKey: String {
        switch self {
        case .phoneLocked: "mobile.computer_terminal.locked"
        case .noInput: "mobile.computer_terminal.locked.no_input"
        }
    }
}

extension ComputerTerminalKey {
    /// The name for VoiceOver. It reads the signs itself.
    var nameKey: String? {
        switch self {
        case .escape: "mobile.computer_terminal.key.escape"
        case .tab: "mobile.computer_terminal.key.tab"
        case .control: "mobile.computer_terminal.key.control"
        case .left: "mobile.computer_terminal.key.left"
        case .down: "mobile.computer_terminal.key.down"
        case .up: "mobile.computer_terminal.key.up"
        case .right: "mobile.computer_terminal.key.right"
        case .pipe, .slash, .dash, .tilde: nil
        }
    }
}
