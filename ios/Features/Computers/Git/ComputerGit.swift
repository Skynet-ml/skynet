import Foundation
import Observation

/// The Git panel of one computer chat: the status of the folder, and the writes that the person confirms.
///
/// Each write starts with `ask` and goes out only from `confirm`. Nothing here sends a write again.
@MainActor
@Observable
final class ComputerGit {
    /// What the person must confirm. It keeps the state of the folder that was on the screen.
    struct Question: Identifiable, Equatable {
        let computerName: String
        let folderName: String
        let seen: ComputerGitSeen
        let actions: [ComputerGitAction]

        var id: [ComputerGitAction] { actions }
    }

    struct Step: Equatable {
        enum State: Equatable {
            case waiting
            case running
            case done
            case failed(ComputerGitProblem)
        }

        let action: ComputerGitAction
        fileprivate(set) var state: State
    }

    struct PullRequestDraft: Equatable {
        var title = ""
        var text = ""
        /// `nil` until the person changes it: the default branch.
        var base: String?
        var isDraft = true
    }

    struct OpenDiff: Equatable {
        let path: String
        fileprivate(set) var diff: ComputerGitDiff?
        fileprivate(set) var problem: ComputerGitProblem?
    }

    /// The panel and its button show only when this is true.
    private(set) var isAllowed: Bool
    /// `nil` until the first status is here. A failed load keeps the last one.
    private(set) var status: ComputerGitStatus?
    private(set) var statusProblem: ComputerGitProblem?
    private(set) var pullRequest: ComputerGitPullRequest?
    private(set) var pullRequestProblem: ComputerGitProblem?
    private(set) var branches: [String]?
    private(set) var branchesProblem: ComputerGitProblem?
    /// The file whose changes are on the screen.
    private(set) var openDiff: OpenDiff?

    private(set) var question: Question?
    /// The steps of the last write. They stay until the person closes them or starts another write.
    private(set) var steps: [Step] = []
    private(set) var isWriting = false

    var message = ""
    var pullRequestDraft = PullRequestDraft()
    var branchSearch = ""
    /// The files that the person switched off for the next commit.
    private var leftOut: Set<String> = []
    private var typedBranch: String?

    @ObservationIgnored private let computerName: String
    /// It suggests the name of a new branch.
    var chatTitle: String
    @ObservationIgnored private let commands: any ComputerGitCommanding
    @ObservationIgnored private let confirming: any ComputerGitConfirming
    /// The number of the last read, and of the newest one that has an answer. An older answer does not count.
    @ObservationIgnored private var statusRead = 0
    @ObservationIgnored private var statusAnswer = 0
    @ObservationIgnored private var branchesRead = 0
    @ObservationIgnored private var branchesAnswer = 0
    @ObservationIgnored private var diffRead = 0
    /// The folder with the commit that the last write made.
    @ObservationIgnored private var newCommit: ComputerGitSeen?
    /// The folder of the last status, also after the limits went off.
    @ObservationIgnored private var lastSeen: ComputerGitSeen?

    init(
        computerName: String, chatTitle: String, isAllowed: Bool, commands: any ComputerGitCommanding,
        confirming: any ComputerGitConfirming
    ) {
        self.computerName = computerName
        self.chatTitle = chatTitle
        self.isAllowed = isAllowed
        self.commands = commands
        self.confirming = confirming
    }

    // MARK: - Reading

    /// Call it when the computer sends new limits. Call it with false when the chat closes: a write that
    /// waits for Face ID then does not go out.
    func limitsChanged(isAllowed: Bool) {
        self.isAllowed = isAllowed
        guard !isAllowed else { return }
        statusAnswer = statusRead
        branchesAnswer = branchesRead
        status = nil
        statusProblem = nil
        pullRequest = nil
        pullRequestProblem = nil
        branches = nil
        branchesProblem = nil
        closeDiff()
        question = nil
    }

    /// The person did not open the command key, so the panel shows nothing of the folder.
    var isLocked: Bool { statusProblem == .notConfirmed || statusProblem == .noPasscode }

    /// Reads the status and the pull request. Call it again when a turn of the agent starts or ends.
    func load() async {
        guard isAllowed else { return }
        statusRead += 1
        let read = statusRead
        do {
            let status = try await commands.status()
            guard read > statusAnswer else { return }
            statusAnswer = read
            show(status)
        } catch {
            // A screen that closes cancels its read. That says nothing about the folder.
            guard read > statusAnswer, !Task.isCancelled else { return }
            statusAnswer = read
            statusProblem = readProblem(error)
            return
        }
        await loadPullRequest(read)
    }

    func loadBranches() async {
        guard isAllowed else { return }
        branchesRead += 1
        let read = branchesRead
        do {
            let branches = try await commands.branches()
            guard read > branchesAnswer else { return }
            branchesAnswer = read
            self.branches = branches
            branchesProblem = nil
        } catch {
            guard read > branchesAnswer, !Task.isCancelled else { return }
            branchesAnswer = read
            branchesProblem = readProblem(error)
        }
    }

    func showDiff(of path: String) async {
        guard isAllowed else { return }
        diffRead += 1
        let read = diffRead
        openDiff = OpenDiff(path: path)
        // The file can go from the status while its diff is open.
        guard let hash = status?.files.first(where: { $0.path == path && $0.canCommit })?.hash else {
            openDiff?.problem = .changed
            return
        }
        do {
            let diff = try await commands.diff(of: ComputerGitChosenFile(path: path, hash: hash))
            if read == diffRead { openDiff?.diff = diff }
        } catch {
            guard read == diffRead, !Task.isCancelled else { return }
            // First the problem: it can close the diff.
            let problem = readProblem(error)
            openDiff?.problem = problem
        }
    }

    func closeDiff() {
        diffRead += 1
        openDiff = nil
    }

    private func loadPullRequest(_ read: Int) async {
        guard let status, status.isOnGitHub, !status.isDefaultBranch, let branch = status.branch else {
            pullRequest = nil
            pullRequestProblem = nil
            return
        }
        do {
            let pullRequest = try await commands.pullRequest(of: branch)
            guard read == statusAnswer else { return }
            // The computer answers for the branch that it is on, and the answer does not name that branch.
            statusRead += 1
            let check = statusRead
            let now = try await commands.status()
            guard check > statusAnswer else { return }
            statusAnswer = check
            let before = ComputerGitSeen(status)
            show(now)
            guard ComputerGitSeen(now).hasSameBranch(as: before) else { return await loadPullRequest(check) }
            self.pullRequest = pullRequest
            pullRequestProblem = nil
            // The text went into this pull request, or nobody can use it now.
            if pullRequest?.state == .open { pullRequestDraft = PullRequestDraft() }
        } catch {
            guard read == statusAnswer, !Task.isCancelled else { return }
            pullRequestProblem = readProblem(error)
        }
    }

    private func show(_ status: ComputerGitStatus) {
        let seen = ComputerGitSeen(status)
        if let lastSeen, !seen.hasSameBranch(as: lastSeen) {
            pullRequest = nil
            pullRequestProblem = nil
            pullRequestDraft = PullRequestDraft()
        }
        lastSeen = seen
        leftOut.formIntersection(status.files.map(\.path))
        if typedBranch == status.branch { typedBranch = nil }
        self.status = status
        statusProblem = nil
    }

    private func readProblem(_ error: any Error) -> ComputerGitProblem {
        let problem = ComputerGitProblem(error)
        if problem == .notAllowed { limitsChanged(isAllowed: false) }
        return problem
    }

    // MARK: - What the person can do

    /// Why every write is closed now.
    var writeProblem: ComputerGitProblem? {
        if !isAllowed { return .notAllowed }
        guard let status, statusProblem == nil else { return .oldStatus }
        if status.isAgentWorking { return .agentWorks }
        return status.problem ?? (status.branch == nil ? .noBranch : nil)
    }

    var pushProblem: ComputerGitProblem? {
        if let problem = directWriteProblem ?? remoteProblem { return problem }
        return status?.ahead == 0 ? .nothingToPush : behindProblem
    }

    /// The status knows only a remote branch with the same name. The branch can follow another one, so the
    /// computer decides if there is something to pull from.
    var pullProblem: ComputerGitProblem? { writeProblem ?? remoteProblem }

    var pullRequestBlock: ComputerGitProblem? {
        if let problem = directWriteProblem ?? remoteProblem { return problem }
        if status?.isOnGitHub == false { return .notOnGitHub }
        return status?.ahead == 0 ? nil : .notPushed
    }

    /// The folder is on the default branch, so a commit needs a new branch first.
    var needsNewBranch: Bool { status?.isDefaultBranch == true }

    private var directWriteProblem: ComputerGitProblem? {
        if let writeProblem { return writeProblem }
        return status?.isDefaultBranch == true ? .defaultBranch : nil
    }

    private var remoteProblem: ComputerGitProblem? { status?.remote == nil ? .noRemote : nil }

    /// The remote refuses a push of a branch that does not have its last commits.
    private var behindProblem: ComputerGitProblem? {
        guard let status, let behind = status.behind, behind > 0 else { return nil }
        return status.ahead == 0 ? .pullFirst : .notFastForward
    }

    // MARK: - Commit

    /// The computer takes this many files in one commit.
    static let mostFiles = 200

    var chosenFiles: [ComputerGitChosenFile] {
        (status?.files ?? []).compactMap { file in
            guard isChosen(file), let hash = file.hash else { return nil }
            return ComputerGitChosenFile(path: file.path, hash: hash)
        }
    }

    var canCommit: Bool {
        !isWriting && directWriteProblem == nil && (1...Self.mostFiles).contains(chosenFiles.count)
            && !trimmed(message).isEmpty && messageProblem == nil
    }

    /// Why the computer would refuse the message.
    var messageProblem: ComputerGitProblem? {
        ComputerGitText.problem(in: trimmed(message), limit: 20_000, tooLong: .longMessage)
    }

    var canCommitAndPush: Bool { canCommit && pushAfterCommitProblem == nil }

    /// Why a push right after the commit cannot work.
    var pushAfterCommitProblem: ComputerGitProblem? { remoteProblem ?? behindProblem }

    /// Not all changed files are in the list, or the person chose more than one commit can have.
    var showsFilesLimit: Bool { status?.isCut == true || chosenFiles.count > Self.mostFiles }

    func isChosen(_ file: ComputerGitFile) -> Bool { file.canCommit && !leftOut.contains(file.path) }

    func choose(_ file: ComputerGitFile, _ isChosen: Bool) {
        if isChosen { leftOut.remove(file.path) } else { leftOut.insert(file.path) }
    }

    func askToCommit(andPush: Bool) {
        guard andPush ? canCommitAndPush : canCommit else { return }
        ask([.commit(message: trimmed(message), files: chosenFiles)] + (andPush ? [.push] : []))
    }

    // MARK: - Branches

    /// The name of the new branch: a suggestion until the person types.
    var newBranch: String {
        get { typedBranch ?? ComputerGitBranchName.suggestion(for: chatTitle, existing: branches ?? []) }
        set { typedBranch = newValue }
    }

    var canMakeBranch: Bool {
        !isWriting && writeProblem == nil && ComputerGitBranchName.isValid(newBranch)
            && branches?.contains(newBranch) != true
    }

    var foundBranches: [String] {
        let search = trimmed(branchSearch)
        return (branches ?? []).filter { search.isEmpty || $0.localizedCaseInsensitiveContains(search) }
    }

    func canSwitch(to branch: String) -> Bool { !isWriting && writeProblem == nil && branch != status?.branch }

    func askToMakeBranch() {
        if canMakeBranch { ask([.makeBranch(newBranch)]) }
    }

    func askToSwitch(to branch: String) {
        if canSwitch(to: branch) { ask([.switchBranch(branch)]) }
    }

    // MARK: - Remote

    var canPush: Bool { !isWriting && pushProblem == nil }
    var canPull: Bool { !isWriting && pullProblem == nil }

    /// The last write made a commit that the remote does not have.
    var canPushAgain: Bool {
        guard canPush, let newCommit, newCommit == status.map(ComputerGitSeen.init), let last = steps.last, last.action == .push,
            case .failed = last.state
        else { return false }
        return true
    }

    /// The commit exists, also when the push after it did not work.
    var hasCommitWithoutPush: Bool {
        guard newCommit != nil, let last = steps.last, last.action == .push, case .failed = last.state else {
            return false
        }
        return true
    }

    var pullRequestBase: String {
        get { pullRequestDraft.base ?? status?.defaultBranch ?? "" }
        set { pullRequestDraft.base = newValue }
    }

    /// Why the computer would refuse the title or the text.
    var pullRequestTextProblem: ComputerGitProblem? {
        ComputerGitText.problem(in: trimmed(pullRequestDraft.title), limit: 256, tooLong: .longTitle, isOneLine: true)
            ?? ComputerGitText.problem(in: trimmed(pullRequestDraft.text), limit: 60_000, tooLong: .longText)
    }

    var canOpenPullRequest: Bool {
        !isWriting && pullRequestBlock == nil && pullRequest?.state != .open
            && !trimmed(pullRequestDraft.title).isEmpty && pullRequestTextProblem == nil
            && ComputerGitBranchName.isValid(pullRequestBase)
            && pullRequestBase != status?.branch
    }

    func askToPush() {
        if canPush { ask([.push]) }
    }

    func askToPull() {
        if canPull { ask([.pull]) }
    }

    func askToOpenPullRequest() {
        guard canOpenPullRequest else { return }
        ask([
            .openPullRequest(
                title: trimmed(pullRequestDraft.title), text: trimmed(pullRequestDraft.text), base: pullRequestBase,
                isDraft: pullRequestDraft.isDraft)
        ])
    }

    // MARK: - Writing

    private func ask(_ actions: [ComputerGitAction]) {
        guard let status else { return }
        question = Question(
            computerName: computerName, folderName: status.folderName, seen: ComputerGitSeen(status), actions: actions)
    }

    func cancel() { question = nil }

    func closeSteps() {
        guard !isWriting else { return }
        steps = []
    }

    /// Does the steps of the question. A step that fails ends the write, and the steps after it do not start.
    func confirm() async {
        guard let question, !isWriting else { return }
        self.question = nil
        let isPushOfNewCommit = question.actions == [.push] && question.seen == newCommit
        if !isPushOfNewCommit { newCommit = nil }
        steps = question.actions.map { Step(action: $0, state: .waiting) }
        isWriting = true
        var seen = question.seen
        var isSent = false
        for index in steps.indices {
            let action = steps[index].action
            // The folder, the agent and the limits can change while the question is open.
            if let problem = stopProblem(action, seen) {
                fail(index, problem)
                break
            }
            steps[index].state = .running
            do {
                try await confirming.confirm(action, seen: seen)
            } catch {
                if case ComputerGitConfirmError.noPasscode = error {
                    fail(index, .noPasscode)
                } else {
                    fail(index, .notConfirmed)
                }
                break
            }
            // They can also change while Face ID is open.
            if let problem = stopProblem(action, seen) {
                fail(index, problem)
                break
            }
            isSent = true
            do {
                let result = try await commands.run(action, seen: seen)
                try finish(action, result, &seen)
                steps[index].state = .done
            } catch {
                fail(index, ComputerGitProblem(error, after: action))
                if case ComputerGitError.refused(.notAllowed) = error { limitsChanged(isAllowed: false) }
                break
            }
        }
        if isSent {
            // The writes stay closed when the next read fails or does not end.
            if isAllowed { statusProblem = .oldStatus }
            await load()
            if branchesRead > 0 { await loadBranches() }
        }
        isWriting = false
    }

    private func fail(_ index: Int, _ problem: ComputerGitProblem) { steps[index].state = .failed(problem) }

    /// Why a confirmed write must not go out. The phone can know that the folder is not as in the question.
    private func stopProblem(_ action: ComputerGitAction, _ seen: ComputerGitSeen) -> ComputerGitProblem? {
        if let writeProblem { return writeProblem }
        guard let status, ComputerGitSeen(status) == seen else { return .changed }
        // A command that is too large must not ask for Face ID.
        do {
            // The id of the chat does not change the size of the body.
            _ = try ComputerGitWire.command(action, seen: seen, chatID: "chat")
        } catch {
            return ComputerGitProblem(error)
        }
        guard case .commit(_, let files) = action else { return nil }
        let isSame = files.allSatisfy { file in
            status.files.contains { $0.path == file.path && $0.hash == file.hash }
        }
        return isSame ? nil : .changed
    }

    /// Takes the result of a step and empties its form, but not text that the person typed after it.
    private func finish(
        _ action: ComputerGitAction, _ result: ComputerGitResult, _ seen: inout ComputerGitSeen
    ) throws {
        switch (action, result) {
        case (.commit(let sent, _), .committed(let commit)):
            // A read from before the commit must not replace the new state.
            statusAnswer = statusRead
            if let status, ComputerGitSeen(status) == seen { self.status?.commit = commit }
            seen.commit = commit
            newCommit = seen
            leftOut = []
            if trimmed(message) == sent { message = "" }
        case (.makeBranch(let name), .done):
            if typedBranch == name { typedBranch = nil }
        case (.openPullRequest, .opened(let opened)):
            // The answer can come after a switch to another branch, or after the limits went off.
            guard let status, status.branch == seen.branch else { break }
            pullRequest = opened
            pullRequestDraft = PullRequestDraft()
        case (.switchBranch, .done), (.pull, .done), (.push, .done):
            break
        default:
            // The answer does not fit the command, so its result is not known.
            throw ComputerGitError.answerLost
        }
    }

    private func trimmed(_ text: String) -> String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
}
