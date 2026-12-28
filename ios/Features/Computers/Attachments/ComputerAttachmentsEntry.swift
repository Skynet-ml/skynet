import Foundation
import SkynetCore
#if canImport(SwiftUI) && canImport(PhotosUI) && canImport(UIKit)
import SwiftUI
#endif

extension ComputerAttachmentUploads: ComputerDraftFiles {}

/// The attachments panel of a chat. The composer sends its files with the next text.
final class ComputerAttachmentsEntry: ComputerPanelEntry {
    let uploads: ComputerAttachmentUploads
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        let link = ComputerAttachmentsLink(context: context)
        uploads = ComputerAttachmentUploads(sender: link, photos: link)
        context.draftFiles = uploads
    }

    /// The chat closed, or the computer took the permission back. The copies of the files must not stay.
    deinit {
        Task { @MainActor [uploads] in uploads.close() }
    }

    var badge: Int { uploads.items.count }

    func contextChanged() {
        guard context.connection == .connected else { return }
        uploads.connectionReturned(isUnlocked: context.unlock.isOpen(context.computer.id))
    }

    #if canImport(SwiftUI) && canImport(PhotosUI) && canImport(UIKit)
    var view: AnyView { AnyView(ComputerAttachmentsPanel(uploads: uploads)) }
    #endif
}

/// Sends the files of the draft with the commands of the relay.
@MainActor
private final class ComputerAttachmentsLink: ComputerAttachmentSending, ComputerPhotoPreparing {
    private struct Begin: Encodable {
        let name: String
        let mediaType: String
        let size: Int
        let sha256: String

        enum CodingKeys: String, CodingKey {
            case name, size, sha256
            case mediaType = "media_type"
        }
    }

    private struct Part: Encodable {
        let transferID: String
        let index: Int
        let data: String

        enum CodingKeys: String, CodingKey {
            case index, data
            case transferID = "transfer_id"
        }
    }

    private struct Transfer: Codable {
        let transferID: String

        enum CodingKeys: String, CodingKey { case transferID = "transfer_id" }
    }

    private struct Media: Decodable {
        let mediaID: String

        enum CodingKeys: String, CodingKey { case mediaID = "media_id" }
    }

    private struct Controls: Decodable {
        struct Model: Decodable {
            let model: String
            let images: Bool?
        }

        let model: String?
        let models: [Model]
    }

    private let context: ComputerPanelContext
    /// The first part of each open transfer that has no answer. The computer takes the last part again.
    private var nextParts: [String: Int] = [:]

    init(context: ComputerPanelContext) { self.context = context }

    func begin(_ offer: ComputerAttachmentOffer) async throws -> ComputerAttachmentTransfer {
        try await openKey()
        let body = Begin(
            name: ComputerAttachmentName.safe(offer.name), mediaType: ComputerAttachmentName.safeType(offer.type),
            size: offer.size, sha256: offer.sha256)
        let transfer: Transfer = try await send(.attachmentsBegin, body)
        return ComputerAttachmentTransfer(id: transfer.transferID, nextPart: nextParts[transfer.transferID] ?? 0)
    }

    func part(_ transferID: String, index: Int, data: Data) async throws {
        try await openKey()
        do {
            _ = try await answer(
                .attachmentsPart, Part(transferID: transferID, index: index, data: data.base64URL))
        } catch ComputerAttachmentError.refused("wrong_part") {
            // The phone does not know which part the computer waits for, so the file starts again.
            try? await cancel(transferID)
            throw ComputerAttachmentError.refused("wrong_part")
        }
        nextParts[transferID] = index + 1
    }

    func end(_ transferID: String) async throws -> String {
        try await openKey()
        let media: Media = try await send(.attachmentsEnd, Transfer(transferID: transferID))
        nextParts[transferID] = nil
        return media.mediaID
    }

    /// It has the device key, so it asks nothing.
    func cancel(_ transferID: String) async throws {
        try check()
        _ = try await answer(.attachmentsCancel, Transfer(transferID: transferID))
        nextParts[transferID] = nil
    }

    /// It asks each time, because the desktop can change the model. The computer refuses an image that still comes.
    func modelSeesNoImages() async -> Bool {
        guard context.policy?.allowedGroups.contains(.controls) == true,
            let command = try? RemoteCommand(.controlsRead, chatID: context.chatID),
            let data = try? await context.relay.send(command, timeout: .seconds(10)),
            let controls = try? JSONDecoder().decode(Controls.self, from: data)
        else { return false }
        return controls.models.first { $0.model == controls.model }?.images == false
    }

    /// The new file has only the pixels: no location, no time and no camera.
    func prepare(_ file: ComputerAttachmentFile, maxBytes: Int) async throws -> ComputerAttachmentFile {
        try await Task.detached {
            let data = try Data(contentsOf: file.url)
            let photo: Data
            switch ChatPhoto.file(data, name: file.name) {
            case .success(let new): photo = new.data
            case .failure(.tooLarge): throw ComputerAttachmentError.refused("too_large")
            case .failure: throw ComputerAttachmentError.refused("unsupported_type")
            }
            guard photo.count <= maxBytes else { throw ComputerAttachmentError.refused("too_large") }
            let isGIF = photo.starts(with: Data("GIF".utf8))
            let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try photo.write(to: url)
            let stem = (file.name as NSString).deletingPathExtension
            return ComputerAttachmentFile(
                url: url, name: stem + (isGIF ? ".gif" : ".jpg"), type: isGIF ? "image/gif" : "image/jpeg")
        }.value
    }

    private func send<Answer: Decodable>(
        _ type: RemoteCommandType, _ body: some Encodable
    ) async throws -> Answer {
        let data = try await answer(type, body)
        guard let answer = try? JSONDecoder().decode(Answer.self, from: data) else {
            throw ComputerAttachmentError.refused("invalid")
        }
        return answer
    }

    private func answer(_ type: RemoteCommandType, _ body: some Encodable) async throws -> Data {
        do {
            return try await context.relay.send(
                RemoteCommand(type, chatID: context.chatID, body: body), timeout: .seconds(60))
        } catch {
            throw Self.error(RelayFailure(error))
        }
    }

    private static func error(_ failure: RelayFailure) -> ComputerAttachmentError {
        switch failure {
        case .answerLost, .unreachable: .answerLost
        case .offline, .sessionEnded, .eventExpired, .badEvent: .connectionLost
        case .locked: .locked(.cancelled)
        case .refused(let code, let reason): .refused(reason.isEmpty ? code : reason)
        case .limit: .refused("limit")
        case .removed, .noConsent, .updateNeeded, .keyChanged: .refused("not_allowed")
        }
    }

    private func openKey() async throws {
        try check()
        do {
            try await context.unlock.unlock(context.computer.id)
        } catch {
            throw ComputerAttachmentError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        try check()
    }

    private func check() throws {
        guard context.policy?.allowedGroups.contains(.attachments) == true else {
            throw ComputerAttachmentError.refused("not_allowed")
        }
        guard context.connection == .connected else { throw ComputerAttachmentError.connectionLost }
    }
}
