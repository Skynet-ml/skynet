import Foundation
import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The changes panel of a chat.
final class ComputerChangesEntry: ComputerPanelEntry {
    let changes: ComputerChanges
    private let context: ComputerPanelContext
    private lazy var work = ComputerWorkReader { [weak self] in await self?.load() }

    init(context: ComputerPanelContext) {
        self.context = context
        changes = ComputerChanges(reader: ComputerChangesLink(context: context))
    }

    /// Keeps a list that the person opened up to date, or says that it can be old. It never asks for Face ID.
    func contextChanged() {
        Task { await load() }
    }

    func workChanged() { work.readAgain() }

    private func load() async {
        guard changes.isStarted, context.connection == .connected else { return }
        await changes.load(asks: false)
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
    func openFile(_ diff: ComputerFileDiff) {
        context.open(.files, item: "./" + diff.file.path + (diff.firstChangedLine.map { ":\($0)" } ?? ""))
    }
}

/// Opens the command key for each read, because all reads of project content need it.
@MainActor
private struct ComputerChangesLink: ComputerChangesReading {
    let context: ComputerPanelContext

    func list(asks: Bool) async throws -> ComputerChangeList {
        try await openKey(asks: asks)
        let answer: ListAnswer = try await send(.changesList, asks: asks)
        return ComputerChangeList(
            files: answer.files.filter { !$0.hidden }.map(\.file), hidden: answer.files.count { $0.hidden },
            isCut: answer.truncated, isCompared: answer.compared ?? false)
    }

    func diff(_ path: String, asks: Bool) async throws -> ComputerFileDiff {
        try await openKey(asks: asks)
        let answer: DiffAnswer = try await send(.changesDiff, body: ["path": path], asks: asks)
        // The contract lets the computer leave out the row. The panel cannot show a diff without its counts.
        guard let file = answer.file?.file else { throw ComputerChangesError.refused("no_file") }
        return ComputerFileDiff(file: file, text: answer.diff, isCut: answer.truncated)
    }

    private func send<Answer: Decodable>(
        _ type: RemoteCommandType, body: [String: String] = [:], asks: Bool
    ) async throws -> Answer {
        do {
            let command = try RemoteCommand(type, chatID: context.chatID, body: body)
            let data = try await context.relay.send(command, timeout: .seconds(30))
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            return try decoder.decode(Answer.self, from: data)
        } catch RelayFailure.refused(let code, _) {
            throw ComputerChangesError.refused(code)
        } catch RelayFailure.locked {
            throw asks ? ComputerChangesError.locked(.cancelled) : .keyClosed
        } catch is DecodingError {
            throw ComputerChangesError.refused("bad_answer")
        } catch {
            throw ComputerChangesError.connectionLost
        }
    }

    private func openKey(asks: Bool) async throws {
        guard context.connection == .connected else { throw ComputerChangesError.connectionLost }
        guard asks || context.unlock.isOpen(context.computer.id) else { throw ComputerChangesError.keyClosed }
        do {
            if asks { try await context.unlock.unlock(context.computer.id) }
        } catch {
            throw ComputerChangesError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        guard context.policy?.allowedGroups.contains(.changes) == true else {
            throw ComputerChangesError.refused("not_allowed")
        }
    }
}

private struct ListAnswer: Decodable {
    let files: [FileRow]
    let truncated: Bool
    let compared: Bool?
}

private struct DiffAnswer: Decodable {
    let diff: String
    let truncated: Bool
    let file: FileRow?
}

private struct FileRow: Decodable {
    enum Change: String, Decodable {
        case added, modified, deleted, renamed

        var shown: ComputerChangedFile.Change {
            switch self {
            case .added: .added
            case .modified: .edited
            case .deleted: .deleted
            case .renamed: .renamed
            }
        }
    }
    enum Note: String, Decodable {
        case binary
        case noDiff = "no_diff"
    }

    let path: String
    let change: Change
    let addedLines: Int
    let deletedLines: Int
    let hidden: Bool
    let oldPath: String?
    let note: Note?
    let duringTurn: Bool?

    var file: ComputerChangedFile {
        ComputerChangedFile(
            path: path, oldPath: oldPath, change: change.shown, added: addedLines, removed: deletedLines,
            note: duringTurn == true ? .duringTurn : note.map { $0 == .binary ? .binary : .noDiff })
    }
}
