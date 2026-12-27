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
        // The context has no title of the chat, so the suggested branch name is a general one.
        git = ComputerGit(
            computerName: context.computer.name, chatTitle: "", isAllowed: true,
            commands: ComputerGitLink(context: context), confirming: ComputerGitUnlock(context: context))
    }

    /// Keeps a status that the person opened up to date. It never asks for Face ID.
    func contextChanged() {
        git.limitsChanged(isAllowed: context.policy?.allowedGroups.contains(.git) == true)
        guard git.status != nil || git.statusProblem == .notSent, context.connection == .connected,
            context.unlock.isOpen(context.computer.id)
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
    func openFile(_ path: String) { context.open(.files, item: "./" + path) }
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

/// Opens the command key for each read, because all reads of project content need it.
@MainActor
private struct ComputerGitLink: ComputerGitCommanding {
    let context: ComputerPanelContext

    func status() async throws -> ComputerGitStatus {
        try await openKey()
        // SKY-1733: send `git.status`.
        throw ComputerGitError.notSent
    }

    func diff(of path: String) async throws -> ComputerGitDiff {
        try await openKey()
        // SKY-1733: send `git.diff`.
        throw ComputerGitError.notSent
    }

    func branches() async throws -> [String] {
        try await openKey()
        // SKY-1733: send `git.branches`.
        throw ComputerGitError.notSent
    }

    func pullRequest(of branch: String) async throws -> ComputerGitPullRequest? {
        try await openKey()
        // SKY-1733: send `git.pull_request`.
        throw ComputerGitError.notSent
    }

    func run(_ action: ComputerGitAction, seen: ComputerGitSeen) async throws -> ComputerGitResult {
        // The limits can change while the person looks at the question of Face ID.
        try check()
        // SKY-1733: send the command of `action` with `seen`.
        throw ComputerGitError.notSent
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
