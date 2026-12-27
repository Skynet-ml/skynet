import SkynetCore
#if canImport(SwiftUI) && canImport(UIKit)
import SwiftUI
#endif

/// The files panel of a chat.
final class ComputerFilesEntry: ComputerPanelEntry {
    let model: ComputerFilesModel
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        model = ComputerFilesModel(computer: ComputerFilesLink(context: context))
    }

    func contextChanged() {
        model.update(folders: (context.policy?.folders ?? []).map { ComputerFileFolder(id: $0.id, name: $0.name) })
    }

    /// Opens a path such as `src/main.py:12`. A text that names no file only opens the panel.
    func show(_ item: String, in folderID: String?) {
        guard let folderID, let file = ComputerFileReference(item) else { return }
        Task { [model] in await model.open(file.path, line: file.line, in: folderID) }
    }

    #if canImport(SwiftUI) && canImport(UIKit)
    var view: AnyView {
        AnyView(
            ComputerFilesPanel(
                model: model,
                blocks: ComputerFileBlocks(
                    code: { AnyView(ComputerFileText(code: $0)) },
                    markdown: { text in
                        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
                        return AnyView(
                            ComputerFileText(code: ComputerFileCode(lines: lines, language: "md", shownLine: nil)))
                    })))
    }
    #endif
}

/// Opens the command key for each read, because all reads of project content need it.
@MainActor
private struct ComputerFilesLink: ComputerFileReading {
    let context: ComputerPanelContext

    func list(_ folderID: String, path: String, after: String?) async throws -> ComputerFilePage {
        try await openKey(folderID)
        // SKY-1733: send `files.list`.
        throw ComputerFileError.connectionLost
    }

    func search(_ folderID: String, query: String) async throws -> ComputerFileMatches {
        try await openKey(folderID)
        // SKY-1733: send `files.search`.
        throw ComputerFileError.connectionLost
    }

    func read(_ folderID: String, path: String, offset: Int, version: String?) async throws -> ComputerFilePart {
        try await openKey(folderID)
        // SKY-1733: send `files.read`.
        throw ComputerFileError.connectionLost
    }

    private func openKey(_ folderID: String) async throws {
        guard context.connection == .connected else { throw ComputerFileError.connectionLost }
        do {
            try await context.unlock.unlock(context.computer.id)
        } catch {
            throw ComputerFileError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        guard let policy = context.policy, policy.allowedGroups.contains(.files),
            policy.folders.contains(where: { $0.id == folderID })
        else { throw ComputerFileError.refused("not_allowed") }
    }
}
