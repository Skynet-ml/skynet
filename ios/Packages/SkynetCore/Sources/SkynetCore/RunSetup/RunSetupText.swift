import Foundation

// Which text of the app's catalog says what the run setup shows. The view reads the text. The server's
// own text stays out: it can name prices.

public struct RunSetupText: Sendable, Equatable {
    static let prefix = "mobile.run_setup."

    /// The full catalog key.
    public let key: String
    /// The only value of the text, if it has one.
    public let argument: String?

    /// - Parameter name: The key after `mobile.run_setup.`.
    public init(_ name: String, _ argument: String? = nil) {
        key = Self.prefix + name
        self.argument = argument
    }

    init(shared key: String) {
        self.key = key
        argument = nil
    }
}

extension RunSetupFlow.Step {
    public var title: RunSetupText {
        switch self {
        case .connect: RunSetupText("connect.title")
        case .repository: RunSetupText("repository.title")
        case .goal: RunSetupText("goal.title")
        case .review: RunSetupText("review.title")
        case .start: RunSetupText("start.title")
        }
    }
}

extension GitHubConnectModel.Notice {
    public var text: RunSetupText {
        switch self {
        case .cancelled: RunSetupText("connect.cancelled")
        case .declined: RunSetupText("connect.declined")
        case .wrongAnswer: RunSetupText("connect.wrong_answer")
        case .notConnectedYet: RunSetupText("connect.not_yet")
        case .failed(let problem): problem.text
        }
    }
}

extension RunSetupProblem {
    public var text: RunSetupText {
        switch self {
        case .noConnection: RunSetupText(shared: "errors.network")
        case .gitHubNeeded: RunSetupText("connect.expired")
        case .consentNeeded: RunSetupText("problem.consent")
        case .balanceEmpty: RunSetupBlocker.balanceEmpty.text
        case .notCovered: RunSetupText(shared: MoneyNotice.notCovered.rawValue)
        case .limitTooLow: RunSetupText("problem.limit_low")
        case .keyFailed: RunSetupText("problem.key")
        case .setupChanged: RunSetupText("problem.changed")
        case .openOnAnotherDevice: RunSetupText("lease.other")
        case .fieldMissing: RunSetupText("problem.incomplete")
        case .onComputer: RunSetupText("computer.saved")
        case .checkFailed: RunSetupText("problem.check")
        case .tooManyRuns: RunSetupText("problem.too_many")
        case .storageFull: RunSetupText("problem.storage")
        case .notFound: RunSetupText(shared: "errors.not_found")
        case .other(let status):
            switch status {
            case 401: RunSetupText(shared: "errors.session_expired")
            case 403: RunSetupText(shared: "errors.forbidden")
            case 429: RunSetupText(shared: "errors.rate_limit")
            case let status? where status >= 500: RunSetupText(shared: "errors.server")
            default: RunSetupText(shared: "errors.generic")
            }
        }
    }
}

extension RunSetupReviewModel.Notice {
    public var text: RunSetupText {
        switch self {
        case .setupChanged: RunSetupProblem.setupChanged.text
        case .changeUnconfirmed: RunSetupText("problem.change_open")
        case .startUnconfirmed: RunSetupText("problem.start_open")
        case .problem(let problem): problem.text
        }
    }
}

extension RunSetupTurn {
    /// What the setup does not have, one line for each text. Empty when it has all.
    public var notes: [RunSetupText] {
        var reasons: [Reason] = []
        for item in unsaved where !reasons.contains(item.reason) { reasons.append(item.reason) }
        return reasons.flatMap { reason in
            var texts = reason.texts
            for item in unsaved where item.reason == reason {
                let part = RunSetupField(item.field).text
                if !texts.contains(part) { texts.append(part) }
            }
            return texts
        }
    }
}

extension RunSetupTurn.Reason {
    fileprivate var texts: [RunSetupText] {
        switch self {
        case .needsWeb: [RunSetupText("save.left_out")]
        case .otherDevice: [RunSetupText("save.locked")]
        case .ended: [RunSetupText("save.ended")]
        case .storageFull: [RunSetupProblem.storageFull.text, RunSetupText("save.failed")]
        case .failed: [RunSetupText("save.failed")]
        }
    }
}

extension RunSetupLease {
    /// Why the setup is read-only. `nil` while the phone can change it or does not know.
    public var text: RunSetupText? {
        switch self {
        case .unknown, .held: nil
        case .otherDevice: RunSetupText("lease.other")
        case .agent: RunSetupText("lease.agent")
        }
    }
}

extension RunSetupField {
    public var text: RunSetupText {
        switch self {
        case .goal: RunSetupText("goal.title")
        case .repository: RunSetupText("repository.title")
        case .paths: RunSetupText("review.paths")
        case .localFolder: RunSetupDesktopPart.localFolder.text
        case .inputs: RunSetupText("review.inputs")
        case .engine: RunSetupText("review.engine")
        case .model: RunSetupText("review.model")
        case .metric: RunSetupText("review.metric")
        case .limit: RunSetupText("review.limit")
        case .other: RunSetupText("computer.other")
        }
    }
}

extension RunSetupDesktopPart {
    public var text: RunSetupText {
        switch self {
        case .metricCode: RunSetupText("computer.metric_code")
        case .inputs: RunSetupText("review.inputs")
        case .localFolder: RunSetupText("computer.local_folder")
        case .localCLI: RunSetupText("computer.local_cli")
        case .shinkaEvolve: RunSetupText("computer.shinka_evolve")
        case .engineSettings: RunSetupText("computer.engine_settings")
        case .newSecret(let name?): RunSetupText("computer.new_secret_named", name)
        case .newSecret(nil): RunSetupText("computer.new_secret")
        case .secretHost(let name): RunSetupText("computer.secret_host", name)
        case .other: RunSetupText("computer.other")
        }
    }
}

extension RunSetupBlocker {
    public var text: RunSetupText {
        switch self {
        case .missing(let field): field.text
        case .onComputer(let part): part.text
        case .choosePayment: RunSetupText("blocker.payment")
        case .keyFails(_, let provider): RunSetupText("blocker.key", KeyProvider.name(of: provider))
        case .creditFails: RunSetupText("blocker.credit")
        case .repository(let problem): problem.text
        case .limitMissing: RunSetupText("blocker.limit_missing")
        case .limitAboveBalance: RunSetupText("blocker.limit_above_balance")
        case .balanceEmpty: RunSetupText("blocker.balance_empty")
        }
    }
}

extension RunSetupReviewModel.State {
    /// The parts that the chat can still fill.
    public var missing: [RunSetupBlocker] {
        blockers.filter { if case .missing(let field) = $0 { field != .localFolder } else { false } }
    }

    /// The parts that keep the start on the computer.
    public var onComputer: [RunSetupBlocker] {
        blockers.filter { if case .onComputer = $0 { true } else { false } }
    }

    /// What the person can fix on the review.
    public var fixable: [RunSetupBlocker] {
        blockers.filter {
            switch $0 {
            case .missing, .onComputer: false
            default: true
            }
        }
    }
}

extension RunRepeatModel.Prompt {
    public var title: RunSetupText { RunSetupText("repeat.\(name)_title") }
    public var explanation: RunSetupText { RunSetupText("repeat.\(name)_body") }
    public var action: RunSetupText { RunSetupText("repeat.\(name)") }

    private var name: String {
        switch self {
        case .restart: "restart"
        case .replaceSetup: "replace"
        }
    }
}

extension RunRepeatModel.Problem {
    public var text: RunSetupText {
        switch self {
        case .stateChanged: RunSetupText(shared: RunControlProblem.stateChanged.textKey)
        case .restartNeedsCopy: RunSetupText("repeat.needs_copy")
        case .cannotRestart: RunSetupText("repeat.cannot_restart")
        case .cannotCopy: RunSetupText("repeat.cannot_copy")
        case .needsComputer: RunSetupText("computer.title")
        case .needsChat: RunSetupText("repeat.needs_chat")
        case .unconfirmed: RunSetupText(shared: RunControlProblem.unconfirmed.textKey)
        case .other(let problem): problem.text
        }
    }
}

/// A budget limit that a person types.
public enum RunSetupLimit {
    /// Reads an amount such as `3`, `3.5` or `3,50`, also with the digits of another script.
    /// `nil` for anything else, so that no part of a wrong text becomes a limit.
    public static func cents(from text: String) -> Int? {
        let parts = text.trimmingCharacters(in: .whitespacesAndNewlines)
            .split(omittingEmptySubsequences: false) { ".,\u{066B}".contains($0) }
        guard parts.count <= 2, let whole = parts.first, !whole.isEmpty, whole.count <= 6 else { return nil }
        let fraction = parts.count == 2 ? parts[1] : ""
        guard fraction.count <= 2 else { return nil }
        var cents = 0
        for character in whole + fraction + String(repeating: "0", count: 2 - fraction.count) {
            guard let digit = character.wholeNumberValue, (0...9).contains(digit) else { return nil }
            cents = cents * 10 + digit
        }
        return cents > 0 ? cents : nil
    }

    /// The text that the field starts with.
    public static func text(cents: Int) -> String {
        let rest = cents % 100
        return rest == 0 ? "\(cents / 100)" : "\(cents / 100).\(rest < 10 ? "0" : "")\(rest)"
    }
}

/// The handle of "Slide to start". It moves along the reading direction. All values are in points.
public struct RunSetupSlide: Sendable, Equatable {
    /// How far the handle can move.
    public let length: Double
    public let isRightToLeft: Bool

    public init(trackWidth: Double, handleWidth: Double, isRightToLeft: Bool) {
        length = max(0, trackWidth - handleWidth)
        self.isRightToLeft = isRightToLeft
    }

    /// The way that the handle made, from a horizontal move of the finger (positive to the right).
    public func distance(translation: Double) -> Double {
        min(length, max(0, isRightToLeft ? -translation : translation))
    }

    /// The left edge of the handle.
    public func position(distance: Double) -> Double {
        isRightToLeft ? length - distance : distance
    }

    /// A short pull or an accidental touch does not start a run.
    public func completes(distance: Double) -> Bool {
        length > 0 && distance >= length * 0.9
    }
}
