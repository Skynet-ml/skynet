import Foundation

struct ComputerGitFile: Identifiable, Equatable, Sendable {
    enum Change: CaseIterable, Sendable { case added, edited, deleted, renamed }

    /// The path in the folder of the chat.
    let path: String
    var oldPath: String?
    var change: Change
    /// The hash of the present content. `nil` for a file that no command can name.
    var hash: String?
    var isPrivate = false

    var id: String { path }
    var canCommit: Bool { hash != nil && !isPrivate }
}

/// The folder of the chat, as the computer reports it.
struct ComputerGitStatus: Equatable, Sendable {
    /// The opaque id of the folder. The phone never sees the full path.
    var folderID: String
    var folderName: String
    /// The way from the approved folder to the repository. `nil` when the computer did not say it.
    var folderPath: String?
    /// `nil` when the folder is on a commit and not on a branch.
    var branch: String?
    /// The computer refuses a commit and a push on this branch.
    var isDefaultBranch: Bool
    /// The base of a new pull request.
    var defaultBranch: String?
    /// `nil` in a repository with no commit.
    var commit: String?
    /// The address of the remote. `nil` when there is none.
    var remote: String?
    /// The computer compares it with its remotes, also with the parts that the address does not show.
    var remoteKey: String
    /// False when the computer can push, but cannot open a pull request.
    var isOnGitHub: Bool
    /// `nil` when the remote does not have the branch.
    var ahead: Int?
    var behind: Int?
    var files: [ComputerGitFile]
    /// The folder has more changed files than `files`.
    var isCut = false
    var isAgentWorking: Bool
    /// Why the computer refuses each write now, such as a merge that is not finished.
    var problem: ComputerGitProblem?
}

/// The uncommitted changes of one file.
struct ComputerGitDiff: Equatable, Sendable {
    /// The hunks of a unified diff. Empty when there are no lines to show, as for a picture.
    var text: String
    /// The diff goes on after `text`.
    var isCut: Bool

    /// The lines to show. A file from Windows has a return at the end of each line, and that is not a change.
    static func lines(of text: String) -> [String] {
        text.unicodeScalars.split(separator: "\n", omittingEmptySubsequences: false).map { line in
            String(line.last == "\r" ? line.dropLast() : line).replacing("\t", with: "    ")
        }
    }
}

struct ComputerGitPullRequest: Equatable, Sendable {
    enum State: CaseIterable, Sendable { case open, merged, closed }

    struct Check: Equatable, Sendable {
        enum State: CaseIterable, Sendable { case running, passed, failed, skipped }

        var name: String
        var state: State
    }

    var number: Int
    var title: String
    var address: String
    var state: State
    var isDraft: Bool
    var checks: [Check]

    /// `nil` for an address that a browser must not open.
    var link: URL? {
        guard let url = URL(string: address), url.scheme == "https", url.host() != nil else { return nil }
        return url
    }
}

/// What the person saw. Each write carries it, and the computer refuses the write when a part changed.
struct ComputerGitSeen: Equatable, Sendable {
    var folderID: String
    var branch: String?
    var commit: String?
    var remote: String?
    var remoteKey: String

    init(_ status: ComputerGitStatus) {
        folderID = status.folderID
        branch = status.branch
        commit = status.commit
        remote = status.remote
        remoteKey = status.remoteKey
    }

    /// The remote key is new after each start of the computer app, so it does not count here.
    func hasSameBranch(as other: ComputerGitSeen) -> Bool {
        folderID == other.folderID && branch == other.branch && remote == other.remote
    }
}

struct ComputerGitChosenFile: Hashable, Sendable {
    let path: String
    /// The hash from the status that the person saw.
    let hash: String
}

/// Everything that the phone can write. There is no other Git action.
enum ComputerGitAction: Hashable, Sendable {
    /// Makes the branch at the present commit and switches to it.
    case makeBranch(String)
    case switchBranch(String)
    case commit(message: String, files: [ComputerGitChosenFile])
    /// Only fast-forward.
    case pull
    /// Pushes the present branch.
    case push
    case openPullRequest(title: String, text: String, base: String, isDraft: Bool)
}

enum ComputerGitResult: Equatable, Sendable {
    case done
    /// The id of the new commit.
    case committed(String)
    case opened(ComputerGitPullRequest)
}

enum ComputerGitError: Error, Equatable {
    /// The command did not leave the phone.
    case notSent
    /// The command left the phone and no answer came. The computer may have done the work.
    case answerLost
    case refused(ComputerGitProblem)
    /// The person did not open the command key for a read, so nothing was sent.
    case locked(UnlockFailure)
}

/// The `git` commands of one chat. Each error is a `ComputerGitError`.
///
/// `run` sends the command one time. It never repeats it, also not after a new connection.
protocol ComputerGitCommanding: Sendable {
    func status() async throws -> ComputerGitStatus
    func diff(of file: ComputerGitChosenFile) async throws -> ComputerGitDiff
    func branches() async throws -> [String]
    /// The pull request of a branch, or `nil` when it has none.
    func pullRequest(of branch: String) async throws -> ComputerGitPullRequest?
    func run(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws -> ComputerGitResult
}

enum ComputerGitConfirmError: Error {
    case cancelled
    /// The phone has no Face ID, no Touch ID and no passcode.
    case noPasscode
}

/// Asks with Face ID or the passcode, and opens the command key for one command.
///
/// It asks for each call, also when an earlier question opened the key.
@MainActor
protocol ComputerGitConfirming {
    func confirm(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws
}
