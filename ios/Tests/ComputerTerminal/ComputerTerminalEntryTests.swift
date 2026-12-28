import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerTerminalEntryTests {
    private let world = World()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: FakeTerminalRelay(), unlock: world.unlock, hasConsent: true))
        allow([.terminal])
    }

    private func allow(_ groups: Set<ComputerCommandGroup>) {
        panels.update(
            policy: ComputerPolicy(
                highestMode: .supervised, supportedGroups: groups, allowedGroups: groups,
                folders: [.init(id: "f1", name: "web"), .init(id: "f2", name: "api")]))
    }

    private func terminals() throws -> ComputerTerminals {
        try #require(panels.entry(.terminal) as? ComputerTerminalEntry).terminals
    }

    @Test func theFolderOfTheChatIsTheFirstChoice() throws {
        let terminals = try terminals()
        #expect(terminals.computerName == "Studio" && terminals.isAllowed)
        #expect(terminals.folders.map(\.id) == ["f1", "f2"])
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f2"))
        #expect(terminals.folders.map(\.id) == ["f2", "f1"])
        // The person did not approve this folder.
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f3"))
        #expect(terminals.folders.map(\.id) == ["f1", "f2"])
    }

    @Test func aClosedPanelAndNoConnectionAskForNoFaceID() async throws {
        let terminals = try terminals()
        await terminals.load()
        #expect(terminals.problem == .notSent)
        await terminals.start(in: terminals.folders[0])
        #expect(terminals.current?.state == .failed(.notSent))
        panels.update(connection: .connected)
        await settleTasks()
        #expect(world.key.questions == 0)
    }

    @Test func aCancelLocksThePanelAndEachOpenAsksAgain() async throws {
        panels.update(connection: .connected)
        let terminals = try terminals()
        world.key.error = .noPasscode
        await terminals.load()
        #expect(terminals.lockReason == .noPasscode)
        world.key.error = .cancelled
        await terminals.load()
        #expect(terminals.lockReason == .cancelled)
        world.key.error = nil
        await terminals.load()
        await terminals.load()
        #expect(world.key.questions == 3 && terminals.lockReason == nil)
        await terminals.start(in: terminals.folders[0])
        #expect(world.key.questions == 4)
        #expect(terminals.running == [] && terminals.current?.state == .running)
        #expect(terminals.current?.info == ComputerTerminalInfo(id: "t1", folderName: "web"))
    }

    @Test func aPermissionThatEndsDuringFaceIDStartsNothing() async throws {
        panels.update(connection: .connected)
        let terminals = try terminals()
        world.key.during = { allow([.files]) }
        await terminals.start(in: terminals.folders[0])
        #expect(terminals.current?.state == .ended(.switchedOff) && panels.entry(.terminal) == nil)
    }
}
