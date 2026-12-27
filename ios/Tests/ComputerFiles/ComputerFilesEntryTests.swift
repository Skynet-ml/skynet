import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerFilesEntryTests {
    private let world = World()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: NoRelay(), unlock: world.unlock, hasConsent: true))
        allow(folders: ["f1"])
    }

    private func allow(folders: [String]) {
        panels.update(
            policy: ComputerPolicy(
                highestMode: .supervised, supportedGroups: [.files], allowedGroups: [.files],
                folders: folders.map { .init(id: $0, name: $0) }))
    }

    private func entry() throws -> ComputerFilesEntry {
        try #require(panels.entry(.files) as? ComputerFilesEntry)
    }

    @Test func thePanelHasTheApprovedFoldersAndAsksNothingWhileItIsClosed() throws {
        panels.update(connection: .connected)
        let model = try entry().model
        #expect(model.folders == [ComputerFileFolder(id: "f1", name: "f1")])
        #expect(model.folder?.id == "f1" && model.needsTree)
        allow(folders: ["f2"])
        #expect(model.folder == nil && model.wasTurnedOff)
        #expect(world.key.questions == 0)
    }

    @Test func aCancelLocksThePanelAndOneAnswerOpensAllReads() async throws {
        let model = try entry().model
        await model.start()
        #expect(model.rows.map(\.kind) == [.failed(.offline)] && world.key.questions == 0)

        panels.update(connection: .connected)
        world.key.error = .cancelled
        await model.refresh()
        #expect(model.lock == .cancelled && world.key.questions == 1)

        world.key.error = nil
        await model.refresh()
        await model.find("a")
        await model.open("a")
        #expect(world.key.questions == 2)
        // The real commands wait for SKY-1733.
        #expect(model.lock == nil && model.search == .failed(.offline) && model.file?.phase == .failed(.offline))
    }

    @Test func aFolderThatGoesAwayDuringFaceIDIsNotRead() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        world.key.during = { allow(folders: ["f2"]) }
        await model.start()
        #expect(model.wasTurnedOff && model.rows.isEmpty)
    }

    @Test func aPathOfAnotherPanelOpensItsFile() async throws {
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        let model = try entry().model
        panels.context.open(.files, item: "src/main.py:12")
        #expect(panels.current == .files)
        await eventually("the file opens") { model.file?.path == "src/main.py" }
        #expect(model.file?.line == 12)
        model.closeFile()
        panels.context.open(.files, item: "https://example.com/a.py")
        #expect(model.file == nil)
    }

    @Test func aPathOpensInTheFolderOfItsChat() async throws {
        allow(folders: ["f1", "f2"])
        let model = try entry().model
        #expect(model.folder?.id == "f1")
        panels.context.open(.files, item: "src/main.py", in: "f2")
        await eventually("the file opens") { model.file?.path == "src/main.py" }
        #expect(model.folder?.id == "f2")
        panels.context.open(.files, item: "src/other.py", in: "f3")
        #expect(model.file?.path == "src/main.py")
    }
}
