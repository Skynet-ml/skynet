import Foundation
import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The Git panel of a chat.
final class ComputerGitEntry: ComputerPanelEntry {
    let git: ComputerGit
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        git = ComputerGit(
            computerName: context.computer.name, chatTitle: context.title, isAllowed: true,
            commands: ComputerGitLink(context: context), confirming: ComputerGitUnlock(context: context))
    }

    /// Keeps a status that the person opened up to date. It never asks for Face ID.
    func contextChanged() {
        git.chatTitle = context.title
        git.limitsChanged(isAllowed: context.policy?.allowedGroups.contains(.git) == true)
        guard git.status != nil || git.statusProblem == .notSent || git.statusProblem == .noAnswer,
            context.connection == .connected, context.unlock.isOpen(context.computer.id)
        else { return }
        Task { [git] in await git.load() }
    }

    #if canImport(SwiftUI)
    var view: AnyView {
        let policy = context.policy
        let isFilesOn =
            policy?.supportedGroups.contains(.files) == true && policy?.allowedGroups.contains(.files) == true
        return AnyView(ComputerGitPanel(git: git, openFile: isFilesOn ? openFile : nil))
    }
    #endif

    /// `./` says that the text is a path, also for a name such as `Makefile`.
    /// The files panel reads from the approved folder, and `path` starts in the repository.
    func openFile(_ path: String) {
        guard let status = git.status, let folder = status.folderPath else { return context.open(.files) }
        context.open(.files, item: "./" + (folder.isEmpty ? path : folder + "/" + path), in: status.folderID)
    }
}

/// Asks with Face ID or the passcode for each write.
@MainActor
private struct ComputerGitUnlock: ComputerGitConfirming {
    let context: ComputerPanelContext

    func confirm(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws {
        do {
            try await context.unlock.askAgain(context.computer.id)
        } catch UnlockFailure.noPasscode {
            throw ComputerGitConfirmError.noPasscode
        } catch {
            throw ComputerGitConfirmError.cancelled
        }
    }
}

/// Sends the commands of the chat. All reads of project content need the open command key.
@MainActor
private struct ComputerGitLink: ComputerGitCommanding {
    let context: ComputerPanelContext

    func status() async throws -> ComputerGitStatus {
        let answer: ComputerGitWire.Status = try await read(.gitStatus) { .init(folderID: $0) }
        return answer.status
    }

    func diff(of file: ComputerGitChosenFile) async throws -> ComputerGitDiff {
        let answer: ComputerGitWire.Diff = try await read(.gitDiff) {
            .init(folderID: $0, path: file.path, hash: file.hash)
        }
        return ComputerGitDiff(text: answer.diff, isCut: answer.cut)
    }

    func branches() async throws -> [String] {
        let answer: ComputerGitWire.Branches = try await read(.gitBranches) { .init(folderID: $0) }
        return answer.branches.map(\.name)
    }

    func pullRequest(of branch: String) async throws -> ComputerGitPullRequest? {
        let answer: ComputerGitWire.FoundPullRequest = try await read(.gitReadPullRequest) { .init(folderID: $0) }
        return answer.pullRequest?.pullRequest
    }

    func run(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws -> ComputerGitResult {
        // The limits can change while the person looks at the question of Face ID.
        try check()
        let command = try ComputerGitWire.command(action, seen: seen, chatID: context.chatID)
        // Hooks and a slow remote can take minutes.
        let answer = try await send(command, timeout: .seconds(600))
        do {
            return try ComputerGitWire.result(of: action, from: answer)
        } catch {
            throw ComputerGitError.answerLost
        }
    }

    private func read<Answer: Decodable>(
        _ type: RemoteCommandType, body: (String) -> ComputerGitWire.Read
    ) async throws -> Answer {
        try await openKey()
        // Nobody knows the folder before the chat is loaded.
        guard let folderID = context.folderID else { throw ComputerGitError.notSent }
        let command = try RemoteCommand(type, chatID: context.chatID, body: body(folderID))
        do {
            return try ComputerGitWire.decode(await send(command, timeout: .seconds(120)))
        } catch ComputerGitError.answerLost {
            throw ComputerGitError.refused(.noAnswer)
        } catch ComputerGitError.refused(.answerLost), ComputerGitError.refused(.pullRequestNotConfirmed) {
            throw ComputerGitError.refused(.other)
        } catch is DecodingError {
            throw ComputerGitError.refused(.other)
        }
    }

    private func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        do {
            return try await context.relay.send(command, timeout: timeout)
        } catch let failure as RelayFailure {
            throw ComputerGitError(failure)
        } catch {
            throw ComputerGitError.answerLost
        }
    }

    private func openKey() async throws {
        try check()
        do {
            try await context.unlock.unlock(context.computer.id)
        } catch {
            throw ComputerGitError.locked(error as? UnlockFailure ?? .cancelled)
        }
        try check()
    }

    private func check() throws {
        guard context.policy?.allowedGroups.contains(.git) == true else {
            throw ComputerGitError.refused(.notAllowed)
        }
        guard context.connection == .connected else { throw ComputerGitError.notSent }
    }
}
