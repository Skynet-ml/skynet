/// Why the computer did not do an action, or why the phone does not offer it.
enum ComputerGitProblem: CaseIterable, Equatable, Sendable {
    case notSent
    case answerLost
    case notConfirmed
    case noPasscode
    case notAllowed
    case changed
    case defaultBranch
    case agentWorks
    case noSignIn
    /// A switch would overwrite changes that have no commit.
    case conflicts
    /// A pull would overwrite changes that have no commit.
    case pullConflicts
    /// The folder has files with conflicts, so it cannot make a commit.
    case unsolvedConflicts
    case notOnGitHub
    case privateFile
    case branchExists
    case notFastForward
    /// The remote has commits that the computer does not have.
    case pullFirst
    case pushRefused
    /// The computer cannot reach the remote.
    case noConnection
    case hook
    /// Git on the computer has no name or no signing key.
    case notSetUp
    case busy
    /// The computer has too many commands to do now. It did not start this one.
    case computerBusy
    /// A merge or a rebase is not finished.
    case unfinished
    case fork
    case noDrafts
    /// GitHub did not accept the pull request.
    case pullRequestRefused
    case noRepository
    case other
    /// The last status did not load, so the phone does not know what the person would change.
    case oldStatus
    case noBranch
    /// The branch is new and has no commit.
    case noCommit
    case noRemote
    case notPushed
    case nothingToPush
    /// The branch is open in another folder of the repository.
    case branchInUse
    case badBranchName
    case noGitHubTool
    /// Git on the computer is missing or too old.
    case noGit
    case badTitle
    case longTitle
    case longText
    case longMessage
    case badText
    /// The command does not fit in one message, or the computer refuses its size.
    case tooLarge

    /// An error that the phone does not know can come after the work, so it is a lost answer.
    init(_ error: any Error) {
        self =
            switch error as? ComputerGitError {
            case .notSent: .notSent
            case .answerLost, nil: .answerLost
            case .locked(.cancelled): .notConfirmed
            case .locked(.noPasscode): .noPasscode
            case .refused(let problem): problem
            }
    }

    /// The computer has one reason for all conflicts, so the action tells which files they are.
    init(_ error: any Error, after action: ComputerGitAction) {
        let problem = Self(error)
        self =
            switch (problem, action) {
            case (.conflicts, .commit): .unsolvedConflicts
            case (.conflicts, .pull): .pullConflicts
            default: problem
            }
    }

    /// The reason of a refusal, or the `problem` of a status. The phone has no text for a rare one.
    init(reason: String) {
        self =
            switch reason {
            // After each of these the new status shows what is there now.
            case "changed", "nothing_to_commit", "branch_not_found", "pull_request_exists": .changed
            // A push can reach the remote before Git runs out of time.
            case "timed_out": .answerLost
            // The computer stopped in the middle of the work, and does not know how far it came.
            case "error", "cancelled": .answerLost
            case "default_branch": .defaultBranch
            case "agent_works": .agentWorks
            case "not_signed_in": .noSignIn
            case "conflicts": .conflicts
            case "not_on_github": .notOnGitHub
            case "private_file": .privateFile
            case "branch_exists": .branchExists
            case "branch_in_use": .branchInUse
            case "bad_branch_name": .badBranchName
            case "github_cli_missing": .noGitHubTool
            case "git_missing", "git_too_old": .noGit
            case "bad_message": .badText
            case "too_large": .tooLarge
            case "not_fast_forward": .notFastForward
            case "rejected": .pullFirst
            case "push_refused": .pushRefused
            case "host_unreachable": .noConnection
            case "hooks_changed", "hook_failed", "hook_timeout": .hook
            case "no_identity", "signing_failed": .notSetUp
            case "repository_busy": .busy
            case "merge_in_progress", "rebase_in_progress": .unfinished
            case "fork_not_supported": .fork
            case "drafts_not_supported": .noDrafts
            case "pull_request_failed": .pullRequestRefused
            case "not_repository", "not_repository_root", "unsupported_repository": .noRepository
            case "detached", "detached_head": .noBranch
            case "unborn_branch": .noCommit
            case "no_remote": .noRemote
            case "not_pushed", "no_remote_branch": .notPushed
            default: .other
            }
    }
}
