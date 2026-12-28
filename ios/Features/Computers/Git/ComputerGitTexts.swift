// Keys of the text catalog.

extension ComputerGitProblem {
    var textKey: String {
        switch self {
        case .notSent: "mobile.computer_git.problem.not_sent"
        case .answerLost: "mobile.computer_git.problem.answer_lost"
        case .noAnswer: "mobile.computer_git.problem.no_answer"
        case .notConfirmed: "mobile.computer_git.problem.not_confirmed"
        case .noPasscode: "mobile.computer_git.problem.no_passcode"
        case .notAllowed: "mobile.computer_git.problem.not_allowed"
        case .changed: "mobile.computer_git.problem.changed"
        case .defaultBranch: "mobile.computer_git.problem.default_branch"
        case .agentWorks: "mobile.computer_git.problem.agent_works"
        case .noSignIn: "mobile.computer_git.problem.no_sign_in"
        case .conflicts: "mobile.computer_git.problem.conflicts"
        case .pullConflicts: "mobile.computer_git.problem.pull_conflicts"
        case .unsolvedConflicts: "mobile.computer_git.problem.unsolved_conflicts"
        case .notOnGitHub: "mobile.computer_git.problem.not_on_github"
        case .privateFile: "mobile.computer_git.problem.private_file"
        case .fileRefused: "mobile.computer_git.problem.file_refused"
        case .nothingToCommit: "mobile.computer_git.problem.nothing_to_commit"
        case .branchExists: "mobile.computer_git.problem.branch_exists"
        case .branchNotFound: "mobile.computer_git.problem.branch_not_found"
        case .notFastForward: "mobile.computer_git.problem.not_fast_forward"
        case .pullFirst: "mobile.computer_git.problem.pull_first"
        case .pushRefused: "mobile.computer_git.problem.push_refused"
        case .noConnection: "mobile.computer_git.problem.no_connection"
        case .hook: "mobile.computer_git.problem.hook"
        case .hooksChanged: "mobile.computer_git.problem.hooks_changed"
        case .noIdentity: "mobile.computer_git.problem.no_identity"
        case .signingFailed: "mobile.computer_git.problem.signing_failed"
        case .busy: "mobile.computer_git.problem.busy"
        case .unfinished: "mobile.computer_git.problem.unfinished"
        case .fork: "mobile.computer_git.problem.fork"
        case .noDrafts: "mobile.computer_git.problem.no_drafts"
        case .pullRequestExists: "mobile.computer_git.problem.pull_request_exists"
        case .pullRequestNotConfirmed: "mobile.computer_git.problem.pull_request_not_confirmed"
        case .sameBranch: "mobile.computer_git.problem.same_branch"
        case .noRepository: "mobile.computer_git.problem.no_repository"
        case .other: "mobile.computer_git.problem.other"
        case .oldStatus: "mobile.computer_git.problem.old_status"
        case .noBranch: "mobile.computer_git.problem.no_branch"
        case .noCommit: "mobile.computer_git.problem.no_commit"
        case .noRemote: "mobile.computer_git.problem.no_remote"
        case .noRemoteBranch: "mobile.computer_git.problem.no_remote_branch"
        case .unsupportedRemote: "mobile.computer_git.problem.unsupported_remote"
        case .notPushed: "mobile.computer_git.problem.not_pushed"
        case .remoteDiffers: "mobile.computer_git.problem.remote_differs"
        case .nothingToPush: "mobile.computer_git.problem.nothing_to_push"
        case .computerBusy: "mobile.computer_git.problem.computer_busy"
        case .branchInUse: "mobile.computer_git.problem.branch_in_use"
        case .badBranchName: "mobile.computer_git.problem.bad_branch_name"
        case .noGitHubTool: "mobile.computer_git.problem.no_github_tool"
        case .noGit: "mobile.computer_git.problem.no_git"
        case .badTitle: "mobile.computer_git.problem.bad_title"
        case .longTitle: "mobile.computer_git.problem.long_title"
        case .longText: "mobile.computer_git.problem.long_text"
        case .longMessage: "mobile.computer_git.problem.long_message"
        case .badText: "mobile.computer_git.problem.bad_text"
        case .refusedText: "mobile.computer_git.problem.refused_text"
        case .tooLarge: "mobile.computer_git.problem.too_large"
        }
    }
}

extension ComputerGit.Step.State {
    var textKey: String {
        switch self {
        case .waiting: "mobile.computer_git.step.waiting"
        case .running: "mobile.computer_git.step.running"
        case .done: "mobile.computer_git.step.done"
        case .failed: isResultUnknown ? "mobile.computer_git.step.not_known" : "mobile.computer_git.step.failed"
        }
    }

    /// The computer can have done the work of these problems.
    var isResultUnknown: Bool { self == .failed(.answerLost) || self == .failed(.pullRequestNotConfirmed) }
}

extension ComputerGitFile.Change {
    var textKey: String {
        switch self {
        case .added: "mobile.computer_git.change.added"
        case .edited: "mobile.computer_git.change.edited"
        case .deleted: "mobile.computer_git.change.deleted"
        case .renamed: "mobile.computer_git.change.renamed"
        }
    }
}

extension ComputerGitPullRequest.State {
    var textKey: String {
        switch self {
        case .open: "mobile.computer_git.pull_request.open"
        case .merged: "mobile.computer_git.pull_request.merged"
        case .closed: "mobile.computer_git.pull_request.closed"
        }
    }
}

extension ComputerGitPullRequest.Check.State {
    var textKey: String {
        switch self {
        case .running: "mobile.computer_git.check.running"
        case .passed: "mobile.computer_git.check.passed"
        case .failed: "mobile.computer_git.check.failed"
        case .skipped: "mobile.computer_git.check.skipped"
        }
    }
}

extension ComputerGitAction {
    var textKey: String {
        switch self {
        case .makeBranch: "mobile.computer_git.action.make_branch"
        case .switchBranch: "mobile.computer_git.action.switch_branch"
        case .commit: "mobile.computer_git.action.commit"
        case .pull: "mobile.computer_git.action.pull"
        case .push: "mobile.computer_git.action.push"
        case .openPullRequest: "mobile.computer_git.action.open_pull_request"
        }
    }
}
