import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerAttachmentsEntryTests {
    private let world = World()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: NoRelay(), unlock: world.unlock, hasConsent: true))
        allow([.attachments])
    }

    private func allow(_ groups: Set<ComputerCommandGroup>) {
        panels.update(
            policy: ComputerPolicy(highestMode: .supervised, supportedGroups: groups, allowedGroups: groups))
    }

    private func uploads() throws -> ComputerAttachmentUploads {
        try #require(panels.entry(.attachments) as? ComputerAttachmentsEntry).uploads
    }

    private func makeFile() throws -> ComputerAttachmentFile {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try Data("abc".utf8).write(to: url)
        return ComputerAttachmentFile(url: url, name: "notes.txt", type: "text/plain")
    }

    @Test func theFilesArePartOfTheDraft() async throws {
        let uploads = try uploads()
        #expect(panels.context.draftFiles === uploads && panels.context.draftFiles?.isReady == true)
        uploads.add([try makeFile()])
        #expect(panels.badge == 1 && panels.context.draftFiles?.isReady == false)
        await eventually("no connection") { uploads.items[0].phase == .waitingForConnection }
        #expect(world.key.questions == 0)
    }

    @Test func aFileOpensTheKeyAndACancelWaitsForThePerson() async throws {
        let uploads = try uploads()
        uploads.retryPause = .milliseconds(20)
        panels.update(connection: .connected)
        world.key.error = .cancelled
        uploads.add([try makeFile()])
        await eventually("the panel is locked") { uploads.items[0].phase == .locked(.cancelled) }
        #expect(world.key.questions == 1)

        world.key.error = nil
        uploads.tryAgain(uploads.items[0].id)
        await eventually("no answer") { uploads.items[0].phase == .noAnswer }
        #expect(world.key.questions == 2)
    }

    @Test func aReconnectNeverAsksForFaceID() async throws {
        let uploads = try uploads()
        uploads.add([try makeFile()])
        await eventually("no connection") { uploads.items[0].phase == .waitingForConnection }
        panels.update(connection: .connected)
        #expect(uploads.items[0].phase == .locked(.cancelled) && world.key.questions == 0)
    }

    @Test func aPhotoThatThePhoneCannotReadStaysOnThePhone() async throws {
        let uploads = try uploads()
        panels.update(connection: .connected)
        var photo = try makeFile()
        photo.type = "image/heic"
        uploads.add([photo])
        await eventually("the photo fails") { uploads.items[0].phase == .failed(.unsupportedType) }
        #expect(world.key.questions == 0)
    }

    @Test func aPermissionThatEndsDeletesTheCopies() async throws {
        let file = try makeFile()
        let uploads = try uploads()
        uploads.add([file])
        allow([.files])
        #expect(panels.context.draftFiles == nil)
        await eventually("the copy is gone") { !FileManager.default.fileExists(atPath: file.url.path) }
        // The panel is still on the screen for a moment, and a photo can finish its load then.
        let late = try makeFile()
        uploads.add([late])
        #expect(uploads.items.isEmpty && !FileManager.default.fileExists(atPath: late.url.path))
    }
}
