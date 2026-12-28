/// Why the computer did not do an action, or why the phone does not offer it.
enum ComputerGitProblem: CaseIterable, Equatable, Sendable {
    case notSent
    case answerLost
    /// The answer of a read did not come. A read changes nothing, so no work can be done or not done.
    case noAnswer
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
    /// The computer refuses a file for a rule that it does not name.
    case fileRefused
    case nothingToCommit
    case branchExists
    case branchNotFound
    case notFastForward
    /// The remote has commits that the computer does not have.
    case pullFirst
    case pushRefused
    /// The computer cannot reach the remote.
    case noConnection
    /// A hook stopped the work or took too long.
    case hook
    /// Nobody allowed the hooks or programs of the folder yet.
    case hooksChanged
    /// Git on the computer has no name or email.
    case noIdentity
    case signingFailed
    /// Another Git command can hold the folder.
    case busy
    /// The computer has too many commands to do now. It did not start this one.
    case computerBusy
    /// A merge or a rebase is not finished.
    case unfinished
    case fork
    case noDrafts
    case pullRequestExists
    /// The computer has one reason for a refusal, a lost answer and a stop, so the pull request can be open.
    case pullRequestNotConfirmed
    case sameBranch
    case noRepository
    case other
    /// The last status did not load, so the phone does not know what the person would change.
    case oldStatus
    case noBranch
    /// The branch is new and has no commit.
    case noCommit
    case noRemote
    case noRemoteBranch
    case unsupportedRemote
    /// The phone knows that the branch has commits to push.
    case notPushed
    /// The remote is behind the branch, ahead of it, or has no such branch.
    case remoteDiffers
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
    /// The computer refuses a text that passed the checks of the phone.
    case refusedText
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

    /// The reason of a refusal, or the `problem` of a status. One reason can have more than one cause,
    /// so its text says only what is true for all of them. `ComputerGitReasonTests` lists each reason.
    init(reason: String) {
        self =
            switch reason {
            case "changed": .changed
            case "nothing_to_commit": .nothingToCommit
            case "branch_not_found": .branchNotFound
            case "pull_request_exists": .pullRequestExists
            // A push can reach the remote before Git runs out of time.
            case "timed_out": .answerLost
            // The computer stopped in the middle of the work, and does not know how far it came.
            case "error", "cancelled": .answerLost
            // The work ran, but its answer did not fit the contract.
            case "bad_answer": .answerLost
            case "default_branch": .defaultBranch
            case "agent_works": .agentWorks
            case "not_signed_in": .noSignIn
            case "conflicts": .conflicts
            case "not_on_github": .notOnGitHub
            case "private_file": .privateFile
            case "file_refused": .fileRefused
            case "branch_exists": .branchExists
            case "branch_in_use": .branchInUse
            case "bad_branch_name": .badBranchName
            case "github_cli_missing": .noGitHubTool
            case "git_missing", "git_too_old": .noGit
            case "bad_message": .refusedText
            case "too_large": .tooLarge
            case "not_fast_forward": .notFastForward
            case "rejected": .pullFirst
            case "push_refused": .pushRefused
            case "host_unreachable": .noConnection
            case "hook_failed", "hook_timeout": .hook
            case "hooks_changed": .hooksChanged
            case "no_identity": .noIdentity
            case "signing_failed": .signingFailed
            case "repository_busy": .busy
            case "merge_in_progress", "rebase_in_progress": .unfinished
            case "fork_not_supported": .fork
            case "drafts_not_supported": .noDrafts
            case "pull_request_failed": .pullRequestNotConfirmed
            case "same_branch": .sameBranch
            case "not_repository", "not_repository_root", "unsupported_repository": .noRepository
            case "detached", "detached_head": .noBranch
            case "unborn_branch": .noCommit
            case "no_remote": .noRemote
            case "no_remote_branch": .noRemoteBranch
            case "unsupported_remote": .unsupportedRemote
            case "not_pushed": .remoteDiffers
            default: .other
            }
    }
}
