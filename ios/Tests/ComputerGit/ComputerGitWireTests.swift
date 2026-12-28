import Foundation
import Testing

@testable import Skynet
@testable import SkynetCore

/// Answers each command as the computer does.
@MainActor
final class FakeGitRelay: ComputerRelay {
    struct Sent {
        let command: RemoteCommand
        let body: NSDictionary
        let timeout: Duration
    }

    static let status = """
        {"folder_id": "f1", "folder_name": "web", "folder_path": "apps/web", "on_default_branch": false, "remote_key": "key-1",
         "on_github": true, "agent_works": false, "truncated": true, "branch": "fix/login",
         "default_branch": "main", "commit": "c0", "ahead": 1, "behind": 0,
         "remote_address": "github.com/me/web", "files": [
          {"path": "a.py", "change": "modified", "private": false, "staged": false, "hash": "h1", "size": 3},
          {"path": "b.py", "change": "renamed", "private": false, "staged": true, "old_path": "c.py", "hash": "h2"},
          {"path": ".env", "change": "added", "private": true, "staged": false},
          {"path": "big.bin", "change": "deleted", "private": false, "staged": false, "blocked": "too_large"}]}
        """

    var answers: [RemoteCommandType: String] = [
        .gitStatus: FakeGitRelay.status,
        .gitBranches: #"{"branches": [{"name": "fix/login", "commit": "c0"}], "remote_branches": ["x"], "truncated": false}"#,
        .gitDiff: ##"{"diff": "+a", "cut": false}"##,
        .gitReadPullRequest: "{}",
        .gitCommit: #"{"branch": "fix/login", "commit": "c1", "changed": true}"#,
        .gitOpenPullRequest: #"{"number": 7, "url": "https://github.com/me/web/pull/7", "draft": true}"#,
    ]
    var failures: [RemoteCommandType: RelayFailure] = [:]
    private(set) var sent: [Sent] = []
    var types: [RemoteCommandType] { sent.map(\.command.type) }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        let body = try JSONSerialization.jsonObject(with: command.body) as? NSDictionary
        sent.append(Sent(command: command, body: body ?? [:], timeout: timeout))
        if let failure = failures[command.type] { throw failure }
        return Data((answers[command.type] ?? "{}").utf8)
    }

    func follow(_ topic: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}

/// The commands that the panel sends, and what it makes of the answers.
@MainActor
@Suite struct ComputerGitWireTests {
    private let world = World()
    private let relay = FakeGitRelay()
    private let panels: ComputerPanels
    private let git: ComputerGit

    init() throws {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true))
        panels.update(
            policy: ComputerPolicy(
                highestMode: .supervised, supportedGroups: [.git], allowedGroups: [.git],
                folders: [.init(id: "f1", name: "web")]))
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        panels.update(connection: .connected)
        git = try #require(panels.entry(.git) as? ComputerGitEntry).git
    }

    private var problems: [ComputerGitProblem?] {
        git.steps.map { if case .failed(let problem) = $0.state { problem } else { nil } }
    }

    private func body(_ type: RemoteCommandType) -> NSDictionary? { relay.sent.last { $0.command.type == type }?.body }

    private static let seen: [String: Any] = [
        "folder_id": "f1", "branch": "fix/login", "commit": "c0", "remote_key": "key-1",
    ]

    private func write(_ more: [String: Any]) -> NSDictionary {
        Self.seen.merging(more) { $1 } as NSDictionary
    }

    @Test func readsTheStatus() async throws {
        await git.load()
        let status = try #require(git.status)
        #expect(body(.gitStatus) == ["folder_id": "f1"] && relay.sent[0].command.chatID == "chat")
        #expect(status.folderName == "web" && status.branch == "fix/login" && status.defaultBranch == "main")
        #expect(status.remote == "github.com/me/web" && status.remoteKey == "key-1" && status.isOnGitHub)
        #expect(status.ahead == 1 && status.behind == 0 && status.isCut && status.problem == nil)
        #expect(
            status.files == [
                ComputerGitFile(path: "a.py", change: .edited, hash: "h1"),
                ComputerGitFile(path: "b.py", oldPath: "c.py", change: .renamed, hash: "h2"),
                ComputerGitFile(path: ".env", change: .added, isPrivate: true),
                ComputerGitFile(path: "big.bin", change: .deleted),
            ])
        await git.showDiff(of: "a.py")
        #expect(body(.gitDiff) == ["folder_id": "f1", "path": "a.py", "hash": "h1"])
    }

    @Test func aStatusWithNoBranchAndAProblemClosesTheWrites() async {
        relay.answers[.gitStatus] = """
            {"folder_id": "f1", "folder_name": "web", "on_default_branch": false, "remote_key": "",
             "on_github": false, "agent_works": false, "truncated": false, "files": [], "problem": "detached_head"}
            """
        await git.load()
        #expect(git.status?.branch == nil && git.writeProblem == .noBranch)
    }

    @Test func aBranchWithNoCommitAsksForTheFirstCommit() async {
        relay.answers[.gitStatus] = """
            {"folder_id": "f1", "folder_name": "web", "branch": "main", "on_default_branch": true, "remote_key": "",
             "on_github": false, "agent_works": false, "truncated": false, "files": [], "problem": "unborn_branch"}
            """
        await git.load()
        #expect(git.status?.branch == "main")
        #expect(git.writeProblem?.textKey == "mobile.computer_git.problem.no_commit")
    }

    @Test func readsThePullRequestAndItsChecks() async {
        relay.answers[.gitReadPullRequest] = """
            {"pull_request": {"number": 7, "url": "https://github.com/me/web/pull/7", "draft": false,
             "title": "Fix", "state": "merged", "base": "main", "commit": "c0", "review": "", "mergeable": "",
             "checks": [{"name": "tests", "state": "failed"}]}}
            """
        await git.load()
        #expect(
            git.pullRequest
                == ComputerGitPullRequest(
                    number: 7, title: "Fix", address: "https://github.com/me/web/pull/7", state: .merged,
                    isDraft: false, checks: [.init(name: "tests", state: .failed)]))
    }

    @Test func eachWriteCarriesWhatThePersonSaw() async throws {
        await git.load()
        git.message = "Fix login"
        git.askToCommit(andPush: true)
        await git.confirm()
        await git.confirm()
        let files = [["path": "a.py", "hash": "h1"], ["path": "b.py", "hash": "h2"]]
        #expect(body(.gitCommit) == write(["message": "Fix login", "files": files]))
        #expect(body(.gitPush) == write(["commit": "c1"]))
        #expect(relay.sent.first { $0.command.type == .gitCommit }?.timeout == .seconds(600))
        #expect(problems == [nil, nil])
    }

    @Test func eachActionHasItsCommand() throws {
        let status = try (ComputerGitWire.decode(Data(FakeGitRelay.status.utf8)) as ComputerGitWire.Status).status
        let actions: [(ComputerGitAction, RemoteCommandType, [String: Any])] = [
            (.makeBranch("new"), .gitMakeBranch, ["name": "new"]),
            (.switchBranch("main"), .gitSwitch, ["name": "main"]),
            (.pull, .gitPull, [:]),
            (
                .openPullRequest(title: "Fix", text: "Why", base: "main", isDraft: true), .gitOpenPullRequest,
                ["title": "Fix", "body": "Why", "base": "main", "draft": true]
            ),
        ]
        for (action, type, more) in actions {
            let command = try ComputerGitWire.command(action, seen: ComputerGitSeen(status), chatID: "chat")
            #expect(command.type == type && command.chatID == "chat")
            #expect(try JSONSerialization.jsonObject(with: command.body) as? NSDictionary == write(more))
        }
        let opened = Data(#"{"number": 7, "url": "https://github.com/me/web/pull/7", "draft": true}"#.utf8)
        #expect(
            try ComputerGitWire.result(of: actions[3].0, from: opened)
                == .opened(
                    ComputerGitPullRequest(
                        number: 7, title: "Fix", address: "https://github.com/me/web/pull/7", state: .open,
                        isDraft: true, checks: [])))
    }

    @Test func aRefusalSaysWhyAndLoadsTheStatus() async {
        await git.load()
        git.message = "Fix login"
        relay.failures[.gitCommit] = .refused(code: "failed", reason: "hook_failed")
        git.askToCommit(andPush: false)
        await git.confirm()
        #expect(problems == [.hook] && relay.types.suffix(3) == [.gitStatus, .gitReadPullRequest, .gitStatus])
        #expect(relay.types.count { $0 == .gitStatus } == 4)
    }

    @Test func aLostAnswerIsNotSentAgain() async {
        await git.load()
        git.message = "Fix login"
        relay.failures[.gitCommit] = .answerLost
        git.askToCommit(andPush: true)
        await git.confirm()
        #expect(problems.first == .answerLost && relay.types.count { $0 == .gitCommit } == 1)
        #expect(!relay.types.contains(.gitPush) && relay.types.count { $0 == .gitStatus } == 4)
    }

    @Test func eachFailureHasItsProblem() {
        let failures: [(RelayFailure, ComputerGitProblem)] = [
            (.unreachable, .notSent), (.offline, .notSent), (.sessionEnded, .answerLost), (.locked, .notConfirmed),
            (.refused(code: "not_allowed"), .notAllowed),
            (.refused(code: "not_allowed", reason: "busy"), .computerBusy),
            // The computer stopped in the middle, and nobody knows how far it came.
            (.refused(code: "failed", reason: "error"), .answerLost),
            (.refused(code: "failed", reason: "cancelled"), .answerLost),
            (.refused(code: "failed", reason: "github_cli_missing"), .noGitHubTool),
            (.refused(code: "failed", reason: "branch_in_use"), .branchInUse),
            (.refused(code: "failed", reason: "git_missing"), .noGit),
            (.refused(code: "failed", reason: "git_too_old"), .noGit),
            (.refused(code: "failed", reason: "bad_branch_name"), .badBranchName),
            (.refused(code: "failed", reason: "bad_message"), .refusedText),
            (.refused(code: "failed", reason: "too_large"), .tooLarge),
            (.refused(code: "failed", reason: "timed_out"), .answerLost),
            (.refused(code: "result_unknown"), .answerLost), (.refused(code: "in_progress"), .answerLost),
            (.refused(code: "failed", reason: "rejected"), .pullFirst),
            (.refused(code: "failed", reason: "fork_not_supported"), .fork),
            (.refused(code: "failed", reason: "a_new_reason"), .other), (.refused(code: "failed"), .other),
        ]
        for (failure, problem) in failures { #expect(ComputerGitProblem(ComputerGitError(failure)) == problem) }
    }

    @Test(arguments: ["error", "cancelled", "bad_answer", "timed_out", "pull_request_failed"])
    func aReadThatStopsInTheMiddleSaysThatItDidNotWork(reason: String) async {
        relay.failures[.gitStatus] = .refused(code: "failed", reason: reason)
        await git.load()
        #expect(git.statusProblem == .other)
    }

    @Test(arguments: [RelayFailure.answerLost, .sessionEnded])
    func aReadWithNoAnswerDoesNotSayThatNothingWasSent(failure: RelayFailure) async {
        relay.failures = [.gitStatus: failure, .gitBranches: failure, .gitDiff: failure]
        await git.load()
        await git.loadBranches()
        #expect(relay.types == [.gitStatus, .gitBranches])
        #expect(git.statusProblem == .noAnswer && git.branchesProblem == .noAnswer)

        relay.failures = [.gitDiff: failure, .gitReadPullRequest: failure]
        await git.load()
        await git.showDiff(of: "a.py")
        #expect(git.status != nil && git.pullRequestProblem == .noAnswer && git.openDiff?.problem == .noAnswer)
    }

    @Test func aStatusWithNoAnswerLoadsAgainWhenTheConnectionComesBack() async throws {
        relay.failures[.gitStatus] = .answerLost
        await git.load()
        #expect(git.status == nil && relay.types == [.gitStatus])
        relay.failures = [:]
        panels.update(connection: .connecting)
        #expect(relay.types == [.gitStatus])
        panels.update(connection: .connected)
        for _ in 0..<200 where git.status == nil { try await Task.sleep(for: .milliseconds(10)) }
        #expect(git.status?.folderID == "f1" && git.statusProblem == nil)
    }

    @Test func noFolderSendsNothing() async {
        panels.update(status: ComputerChatStatus(mode: .supervised))
        await git.load()
        #expect(git.statusProblem == .notSent && relay.sent.isEmpty)
    }
}
