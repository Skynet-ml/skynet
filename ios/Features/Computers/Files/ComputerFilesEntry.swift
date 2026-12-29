import Foundation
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
        model.update(
            folders: (context.policy?.folders ?? []).map { ComputerFileFolder(id: $0.id, name: $0.name) },
            chatFolderID: context.folderID, chatFolderPath: context.folderPath)
    }

    /// Opens a path such as `src/main.py:12`. A text that names no file only opens the panel.
    func show(_ item: String, in folderID: String?) {
        guard let start = folderID == nil ? context.folderPath : "", let folderID = folderID ?? context.folderID,
            let file = ComputerFileReference(item, below: start)
        else { return }
        Task { [model] in await model.open(file.path, line: file.line, in: folderID) }
    }

    #if canImport(SwiftUI) && canImport(UIKit)
    var view: AnyView {
        AnyView(
            ComputerFilesPanel(
                model: model,
                blocks: ComputerFileBlocks(
                    code: { AnyView(ComputerFileText(code: $0)) },
                    markdown: { AnyView(ComputerFileMarkdown(text: $0)) })))
    }
    #endif
}

/// Sends the file commands. It opens the command key for each one, because all reads of project content need it.
@MainActor
private struct ComputerFilesLink: ComputerFileReading {
    /// The contract takes no longer text.
    private static let longestQuery = 256

    let context: ComputerPanelContext

    func list(_ folderID: String, path: String, after: String?) async throws -> ComputerFilePage {
        try await openKey(folderID)
        let answer: ListAnswer = try await send(
            .filesList, ListBody(folderID: folderID, path: path.isEmpty ? nil : path, after: after))
        return ComputerFilePage(
            entries: answer.entries.map { ComputerFileEntry(name: $0.name, isFolder: $0.kind == .folder) },
            next: answer.next)
    }

    func search(_ folderID: String, query: String) async throws -> ComputerFileMatches {
        try await openKey(folderID)
        let answer: SearchAnswer = try await send(
            .filesSearch, SearchBody(folderID: folderID, query: String(query.unicodeScalars.prefix(Self.longestQuery))))
        return ComputerFileMatches(paths: answer.paths, isCut: answer.truncated)
    }

    func read(_ folderID: String, path: String, offset: Int, version: String?) async throws -> ComputerFilePart {
        try await openKey(folderID)
        let answer: ReadAnswer = try await send(
            .filesRead, ReadBody(folderID: folderID, path: path, offset: offset, version: version))
        guard let data = Self.bytes(answer.data) else { throw ComputerFileError.refused("bad_answer") }
        return ComputerFilePart(
            kind: answer.kind.shown, size: answer.size, version: answer.version, data: data, next: answer.next,
            isCut: answer.cut)
    }

    /// The bytes of a base64url text without padding.
    private static func bytes(_ text: String) -> Data? {
        let standard = text.replacing("-", with: "+").replacing("_", with: "/")
        return Data(base64Encoded: standard + String(repeating: "=", count: (4 - standard.utf8.count % 4) % 4))
    }

    private func send<Answer: Decodable>(_ type: RemoteCommandType, _ body: some Encodable) async throws -> Answer {
        do {
            let command = try RemoteCommand(type, body: body)
            return try JSONDecoder().decode(
                Answer.self, from: try await context.relay.send(command, timeout: .seconds(30)))
        } catch RelayFailure.refused(let code, let reason) {
            // `failed` says nothing alone. A plain `not_allowed` means that the person ended the permission.
            let saysMore = code == "failed" || reason == "private" || reason == "busy"
            throw ComputerFileError.refused(saysMore ? reason ?? code : code)
        } catch RelayFailure.locked {
            throw ComputerFileError.locked(.cancelled)
        } catch is DecodingError {
            throw ComputerFileError.refused("bad_answer")
        } catch {
            throw ComputerFileError.connectionLost
        }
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

private struct ListBody: Encodable {
    enum CodingKeys: String, CodingKey {
        case folderID = "folder_id"
        case path, after
    }

    let folderID: String
    let path: String?
    let after: String?
}

private struct SearchBody: Encodable {
    enum CodingKeys: String, CodingKey {
        case folderID = "folder_id"
        case query
    }

    let folderID: String
    let query: String
}

private struct ReadBody: Encodable {
    enum CodingKeys: String, CodingKey {
        case folderID = "folder_id"
        case path, offset, version
    }

    let folderID: String
    let path: String
    let offset: Int
    let version: String?
}

private struct ListAnswer: Decodable {
    struct Entry: Decodable {
        enum Kind: String, Decodable { case folder, file }

        let name: String
        let kind: Kind
    }

    let entries: [Entry]
    let next: String?
}

private struct SearchAnswer: Decodable {
    let paths: [String]
    let truncated: Bool
}

private struct ReadAnswer: Decodable {
    enum Kind: String, Decodable {
        case text, image, other

        var shown: ComputerFilePart.Kind {
            switch self {
            case .text: .text
            case .image: .picture
            case .other: .binary
            }
        }
    }

    let kind: Kind
    let size: Int
    let version: String
    let data: String
    let next: Int?
    let cut: Bool
}
