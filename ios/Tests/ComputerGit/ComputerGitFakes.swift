import Foundation

@testable import Skynet

/// A computer with one folder. It keeps each write that arrives, and a test sets what it answers.
@MainActor
final class FakeGitComputer: ComputerGitCommanding {
    struct Write: Equatable {
        let action: ComputerGitAction
        let seen: ComputerGitSeen
    }

    var current: ComputerGitStatus
    var names = ["main", "fix/login"]
    var pullRequest: ComputerGitPullRequest?
    var statusError: (any Error)?
    var branchesError: (any Error)?
    var pullRequestError: (any Error)?
    /// Runs before the computer answers for the pull request of the branch that it is on then.
    var onPullRequest: (() -> Void)?
    var diffs: [String: ComputerGitDiff] = [:]
    var diffError: (any Error)?
    /// Runs when a diff is read.
    var onDiff: ((String) async -> Void)?
    /// The error for the write with this number, from 0. The work is not done.
    var writeErrors: [Int: any Error] = [:]
    /// The answer to the write with this number does not come, but the work is done.
    var lostAnswers: Set<Int> = []
    var results: [Int: ComputerGitResult] = [:]
    /// Runs when a write arrives.
    var onWrite: (() async -> Void)?
    /// While true, a status read waits for `releaseStatus`. It answers with the status from its start.
    var holdsStatus = false

    private(set) var writes: [Write] = []
    private(set) var statusReads = 0
    private(set) var pullRequestReads: [String] = []
    private var heldStatus: [CheckedContinuation<Void, Never>] = []

    init(_ status: ComputerGitStatus) { current = status }

    func status() async throws -> ComputerGitStatus {
        statusReads += 1
        if let statusError { throw statusError }
        let answer = current
        if holdsStatus { await withCheckedContinuation { heldStatus.append($0) } }
        return answer
    }

    /// The computer app starts again: the folder is the same, and the key of its remote is new.
    func restart() { current.remoteKey = "key-\(UUID().uuidString)" }

    func waitUntilStatusIsHeld() async {
        while heldStatus.isEmpty { await Task.yield() }
    }

    func releaseStatus() {
        holdsStatus = false
        for continuation in heldStatus { continuation.resume() }
        heldStatus = []
    }

    func diff(of file: ComputerGitChosenFile) async throws -> ComputerGitDiff {
        let path = file.path
        await onDiff?(path)
        if let diffError { throw diffError }
        return diffs[path] ?? ComputerGitDiff(text: "", isCut: false)
    }

    func branches() async throws -> [String] {
        if let branchesError { throw branchesError }
        return names
    }

    func pullRequest(of branch: String) async throws -> ComputerGitPullRequest? {
        pullRequestReads.append(branch)
        onPullRequest?()
        if let pullRequestError { throw pullRequestError }
        return pullRequest
    }

    func run(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws -> ComputerGitResult {
        let number = writes.count
        writes.append(Write(action: action, seen: seen))
        await onWrite?()
        if let error = writeErrors[number] { throw error }
        let result = work(action)
        if lostAnswers.contains(number) { throw ComputerGitError.answerLost }
        return results[number] ?? result
    }

    private func work(_ action: ComputerGitAction) -> ComputerGitResult {
        switch action {
        case .makeBranch(let name), .switchBranch(let name):
            if !names.contains(name) { names.append(name) }
            current.branch = name
            current.isDefaultBranch = name == current.defaultBranch
            current.ahead = nil
            current.behind = nil
            return .done
        case .commit(_, let files):
            let paths = files.map(\.path)
            let commit = "commit-\(writes.count)"
            current.files.removeAll { paths.contains($0.path) }
            current.commit = commit
            current.ahead = (current.ahead ?? 0) + 1
            return .committed(commit)
        case .pull:
            current.commit = "pulled"
            current.behind = 0
            return .done
        case .push:
            current.ahead = 0
            current.behind = 0
            return .done
        case .openPullRequest(let title, _, _, let isDraft):
            let opened = ComputerGitPullRequest.sample(title: title, isDraft: isDraft)
            pullRequest = opened
            return .opened(opened)
        }
    }
}

@MainActor
final class FakeGitConfirming: ComputerGitConfirming {
    /// The error for the question with this number, from 0.
    var errors: [Int: ComputerGitConfirmError] = [:]
    var onConfirm: (() async -> Void)?
    private(set) var asked: [FakeGitComputer.Write] = []

    func confirm(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws {
        let number = asked.count
        asked.append(.init(action: action, seen: seen))
        await onConfirm?()
        if let error = errors[number] { throw error }
    }
}

extension ComputerGitStatus {
    static func sample(
        branch: String? = "fix/login", isDefaultBranch: Bool = false, remote: String? = "git@github.com:me/app.git",
        ahead: Int? = 0, behind: Int? = 0,
        files: [ComputerGitFile] = [.sample("a.py"), .sample("b.py"), .sample("c.py")]
    ) -> ComputerGitStatus {
        ComputerGitStatus(
            folderID: "folder-1", folderName: "app", branch: branch, isDefaultBranch: isDefaultBranch,
            defaultBranch: "main", commit: "commit-0", remote: remote, remoteKey: remote ?? "", isOnGitHub: true, ahead: ahead, behind: behind,
            files: files, isAgentWorking: false)
    }
}

extension ComputerGitFile {
    static func sample(_ path: String) -> ComputerGitFile {
        ComputerGitFile(path: path, change: .edited, hash: "hash-of-\(path)")
    }

    static func hidden(_ path: String) -> ComputerGitFile {
        ComputerGitFile(path: path, change: .edited, hash: nil, isPrivate: true)
    }
}

extension ComputerGitPullRequest {
    static func sample(title: String = "Fix login", isDraft: Bool = true) -> ComputerGitPullRequest {
        ComputerGitPullRequest(
            number: 7, title: title, address: "https://github.com/me/app/pull/7", state: .open, isDraft: isDraft,
            checks: [.init(name: "tests", state: .running)])
    }
}
