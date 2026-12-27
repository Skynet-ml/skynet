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
        Task { @MainActor [uploads] in uploads.removeAll() }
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

@MainActor
private struct ComputerAttachmentsLink: ComputerAttachmentSending, ComputerPhotoPreparing {
    let context: ComputerPanelContext

    func begin(_ offer: ComputerAttachmentOffer) async throws -> ComputerAttachmentTransfer {
        try await openKey()
        // SKY-1733: send `attachments.begin`.
        throw ComputerAttachmentError.connectionLost
    }

    func part(_ transferID: String, index: Int, data: Data) async throws {
        try await openKey()
        // SKY-1733: send `attachments.part`.
        throw ComputerAttachmentError.connectionLost
    }

    func end(_ transferID: String) async throws -> String {
        try await openKey()
        // SKY-1733: send `attachments.end`.
        throw ComputerAttachmentError.connectionLost
    }

    /// It has the device key, so it asks nothing.
    func cancel(_ transferID: String) async throws {
        try check()
        // SKY-1733: send `attachments.cancel`.
        throw ComputerAttachmentError.connectionLost
    }

    func prepare(_ file: ComputerAttachmentFile, maxBytes: Int) async throws -> ComputerAttachmentFile {
        // SKY-1713: remove the location and make a JPEG. Until then no photo goes out.
        throw ComputerAttachmentError.connectionLost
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
