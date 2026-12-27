import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerChangesEntryTests {
    private let world = World()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: NoRelay(), unlock: world.unlock, hasConsent: true))
        allow([.changes, .tasks, .files])
    }

    private func allow(_ groups: Set<ComputerCommandGroup>) {
        panels.update(
            policy: ComputerPolicy(highestMode: .supervised, supportedGroups: groups, allowedGroups: groups))
    }

    private func entries() throws -> (ComputerChangesEntry, ComputerTasksEntry) {
        (
            try #require(panels.entry(.changes) as? ComputerChangesEntry),
            try #require(panels.entry(.tasks) as? ComputerTasksEntry)
        )
    }

    @Test func offlineAsksForNoFaceID() async throws {
        let (changes, tasks) = try entries()
        await changes.changes.load()
        await tasks.tasks.load()
        #expect(changes.changes.listFailure == .offline && tasks.tasks.listFailure == .offline)
        #expect(world.key.questions == 0)
    }

    @Test func aReadOpensTheKeyOneTimeAndACancelLocksThePanel() async throws {
        panels.update(connection: .connected)
        let (changes, tasks) = try entries()
        world.key.error = .cancelled
        await changes.changes.load()
        await tasks.tasks.load()
        #expect(changes.changes.listFailure == .locked(.cancelled))
        #expect(tasks.tasks.listFailure == .locked(.cancelled) && tasks.badge == 0)
        #expect(world.key.questions == 2)

        world.key.error = nil
        await changes.changes.load()
        await changes.changes.open("a.py")
        await tasks.tasks.load()
        #expect(world.key.questions == 3)
        // The real commands wait for SKY-1733.
        #expect(changes.changes.listFailure == .offline && tasks.tasks.listFailure == .offline)
    }

    @Test func aClosedPanelNeverAsksForFaceID() async throws {
        panels.update(connection: .connected)
        let (_, tasks) = try entries()
        panels.update(status: ComputerChatStatus(mode: .supervised, turnID: "t1"))
        for _ in 0..<20 { await Task.yield() }
        #expect(world.key.questions == 0 && tasks.tasks.listFailure == nil)

        // With an open key the count follows the chat.
        try await world.unlock.unlock(World.studio.id)
        panels.update(status: ComputerChatStatus(mode: .supervised))
        await eventually("the tasks load") { tasks.tasks.listFailure == .offline }
        #expect(world.key.questions == 1)
    }

    @Test func aPermissionThatEndsDuringFaceIDSendsNothing() async throws {
        panels.update(connection: .connected)
        let (changes, _) = try entries()
        world.key.during = { allow([.tasks]) }
        await changes.changes.load()
        #expect(changes.changes.listFailure == .notAllowed)
    }

    @Test func aFileOfADiffOpensInTheFilesPanel() throws {
        let files = ComputerPanels(context: panels.context) { FakePanel(context: $1) }
        let (changes, _) = try entries()
        files.open(.files)
        #expect(files.current == nil)
        let groups: Set<ComputerCommandGroup> = [.files]
        files.update(
            policy: ComputerPolicy(
                highestMode: .auto, supportedGroups: groups, allowedGroups: groups,
                folders: [.init(id: "f1", name: "web")]))
        files.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        changes.openFile("Makefile")
        #expect(files.current == .files)
        #expect((files.entry(.files) as? FakePanel)?.items == ["./Makefile"])
    }
}
