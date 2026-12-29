import Foundation
import SkynetCore

/// The bodies of the `git` commands and of their answers.
enum ComputerGitWire {
    struct Read: Encodable {
        let folderID: String
        var path: String?
        var hash: String?

        enum CodingKeys: String, CodingKey {
            case folderID = "folder_id"
            case path, hash
        }
    }

    /// The fields of all writes. An empty field stays out of the body.
    private struct Write: Encodable {
        struct File: Encodable {
            let path: String
            let hash: String
        }

        let folderID: String
        let branch: String
        let commit: String
        let remoteKey: String
        var name: String?
        var files: [File]?
        var message: String?
        var title: String?
        var body: String?
        var draft: Bool?
        var base: String?

        enum CodingKeys: String, CodingKey {
            case folderID = "folder_id"
            case remoteKey = "remote_key"
            case branch, commit, name, files, message, title, body, draft, base
        }
    }

    struct Status: Decodable {
        struct File: Decodable {
            let path: String
            let change: String
            let `private`: Bool
            let oldPath: String?
            let hash: String?
        }

        let folderId: String
        let folderName: String
        let folderPath: String?
        let onDefaultBranch: Bool
        let remoteKey: String
        let onGithub: Bool
        let agentWorks: Bool
        let files: [File]
        let truncated: Bool
        let branch: String?
        let defaultBranch: String?
        let commit: String?
        let ahead: Int?
        let behind: Int?
        let remoteAddress: String?
        let problem: String?

        var status: ComputerGitStatus {
            ComputerGitStatus(
                folderID: folderId, folderName: folderName, folderPath: folderPath, branch: branch,
                isDefaultBranch: onDefaultBranch, defaultBranch: defaultBranch, commit: commit,
                remote: remoteAddress, remoteKey: remoteKey,
                isOnGitHub: onGithub, ahead: ahead, behind: behind,
                files: files.map { file in
                    ComputerGitFile(
                        path: file.path, oldPath: file.oldPath, change: Self.changes[file.change] ?? .edited,
                        hash: file.hash, isPrivate: file.private)
                },
                isCut: truncated, isAgentWorking: agentWorks, problem: problem.map(ComputerGitProblem.init(reason:)))
        }

        private static let changes: [String: ComputerGitFile.Change] = [
            "added": .added, "deleted": .deleted, "renamed": .renamed,
        ]
    }

    struct Diff: Decodable {
        let diff: String
        let cut: Bool
    }

    struct Branches: Decodable {
        struct Branch: Decodable { let name: String }

        let branches: [Branch]
    }

    struct FoundPullRequest: Decodable {
        struct Found: Decodable {
            struct Check: Decodable {
                let name: String
                let state: String
            }

            let number: Int
            let url: String
            let draft: Bool
            let title: String
            let state: String
            let checks: [Check]

            var pullRequest: ComputerGitPullRequest {
                ComputerGitPullRequest(
                    number: number, title: title, address: url,
                    state: state == "open" ? .open : state == "merged" ? .merged : .closed, isDraft: draft,
                    checks: checks.map { .init(name: $0.name, state: Self.checkStates[$0.state] ?? .running) })
            }

            private static let checkStates: [String: ComputerGitPullRequest.Check.State] = [
                "passed": .passed, "failed": .failed, "skipped": .skipped,
            ]
        }

        let pullRequest: Found?
    }

    private struct Written: Decodable { let commit: String }

    private struct Opened: Decodable {
        let number: Int
        let url: String
        let draft: Bool
    }

    static func command(
        _ action: ComputerGitAction, seen: ComputerGitSeen, chatID: String
    ) throws -> RemoteCommand {
        // The computer refuses each write without them, so the phone does not offer one.
        guard let branch = seen.branch, let commit = seen.commit else { throw ComputerGitError.refused(.noBranch) }
        var body = Write(folderID: seen.folderID, branch: branch, commit: commit, remoteKey: seen.remoteKey)
        let type: RemoteCommandType
        switch action {
        case .makeBranch(let name):
            type = .gitMakeBranch
            body.name = name
        case .switchBranch(let name):
            type = .gitSwitch
            body.name = name
        case .commit(let message, let files):
            type = .gitCommit
            body.message = message
            body.files = files.map { .init(path: $0.path, hash: $0.hash) }
        case .pull:
            type = .gitPull
        case .push:
            type = .gitPush
        case .openPullRequest(let title, let text, let base, let isDraft):
            type = .gitOpenPullRequest
            body.title = title
            body.body = text
            body.base = base
            body.draft = isDraft
        }
        do {
            return try RemoteCommand(type, chatID: chatID, body: body)
        } catch {
            // The body is too large for one command.
            throw ComputerGitError.refused(.tooLarge)
        }
    }

    static func result(of action: ComputerGitAction, from data: Data) throws -> ComputerGitResult {
        switch action {
        case .commit:
            return .committed(try (decode(data) as Written).commit)
        case .openPullRequest(let title, _, _, _):
            let opened: Opened = try decode(data)
            return .opened(
                ComputerGitPullRequest(
                    number: opened.number, title: title, address: opened.url, state: .open, isDraft: opened.draft,
                    checks: []))
        case .makeBranch, .switchBranch, .pull, .push:
            return .done
        }
    }

    static func decode<Answer: Decodable>(_ data: Data) throws -> Answer {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(Answer.self, from: data)
    }
}

extension ComputerGitError {
    init(_ failure: RelayFailure) {
        switch failure {
        case .answerLost, .badEvent, .eventExpired, .sessionEnded: self = .answerLost
        case .locked: self = .locked(.cancelled)
        // It says the same code when it has too many commands to do. Then the group stays on.
        case .refused("not_allowed", "busy"): self = .refused(.computerBusy)
        case .refused("not_allowed", _): self = .refused(.notAllowed)
        // The computer stopped during the work, or it still works on the command.
        case .refused("result_unknown", _), .refused("in_progress", _): self = .answerLost
        case .refused(_, let reason): self = .refused(ComputerGitProblem(reason: reason))
        case .unreachable, .offline, .removed, .noConsent, .limit, .updateNeeded, .keyChanged: self = .notSent
        }
    }
}
