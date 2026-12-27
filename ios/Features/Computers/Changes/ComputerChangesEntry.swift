import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The changes panel of a chat.
final class ComputerChangesEntry: ComputerPanelEntry {
    let changes: ComputerChanges
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        changes = ComputerChanges(reader: ComputerChangesLink(context: context))
    }

    /// Keeps a list that the person opened up to date. It never asks for Face ID.
    func contextChanged() {
        guard changes.list != nil || changes.listFailure == .offline, context.connection == .connected,
            context.unlock.isOpen(context.computer.id)
        else { return }
        Task { [changes] in await changes.load() }
    }

    #if canImport(SwiftUI)
    var view: AnyView {
        let policy = context.policy
        let isFilesOn =
            policy?.supportedGroups.contains(.files) == true && policy?.allowedGroups.contains(.files) == true
        return AnyView(
            ComputerChangesPanel(changes: changes, openFile: isFilesOn ? openFile : nil) { ComputerDiffText(text: $0) })
    }
    #endif

    /// `./` says that the text is a path, also for a name such as `Makefile`.
    func openFile(_ path: String) { context.open(.files, item: "./" + path) }
}

/// Opens the command key for each read, because all reads of project content need it.
@MainActor
private struct ComputerChangesLink: ComputerChangesReading {
    let context: ComputerPanelContext

    func list() async throws -> ComputerChangeList {
        try await openKey()
        // SKY-1733: send `changes.list` for this chat.
        throw ComputerChangesError.connectionLost
    }

    func diff(_ path: String) async throws -> ComputerFileDiff {
        try await openKey()
        // SKY-1733: send `changes.diff` for this chat.
        throw ComputerChangesError.connectionLost
    }

    private func openKey() async throws {
        guard context.connection == .connected else { throw ComputerChangesError.connectionLost }
        do {
            try await context.unlock.unlock(context.computer.id)
        } catch {
            throw ComputerChangesError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        guard context.policy?.allowedGroups.contains(.changes) == true else {
            throw ComputerChangesError.refused("not_allowed")
        }
    }
}
