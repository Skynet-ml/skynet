import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct ComputerPanelsTests {
    let world = World()

    private var context: ComputerPanelContext {
        ComputerPanelContext(
            computer: World.studio, chatID: "chat", relay: NoRelay(), unlock: world.unlock, hasConsent: true)
    }

    private func fakePanels() -> ComputerPanels { ComputerPanels(context: context) { FakePanel(context: $1) } }

    private func policy(
        supported: Set<ComputerCommandGroup> = Set(ComputerCommandGroup.allCases),
        allowed: Set<ComputerCommandGroup> = Set(ComputerCommandGroup.allCases)
    ) -> ComputerPolicy {
        ComputerPolicy(
            highestMode: .supervised, supportedGroups: supported, allowedGroups: allowed,
            folders: [.init(id: "f1", name: "web"), .init(id: "f2", name: "api")])
    }

    @Test func aPanelThatIsOffIsNotThere() {
        let panels = fakePanels()
        #expect(panels.visible.isEmpty)
        panels.update(policy: policy())
        #expect(panels.visible == [.controls, .changes, .tasks, .attachments, .terminal, .files, .git])
        panels.update(policy: policy(supported: [.chats, .changes, .git], allowed: [.chats, .changes, .files]))
        #expect(panels.visible == [.changes])
        panels.open(.git)
        #expect(panels.current == nil)
        #expect(panels.entry(.git) == nil)
    }

    @Test func aPanelThatIsTurnedOffClosesAndForgets() throws {
        let panels = fakePanels()
        panels.update(policy: policy())
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f2", folderPath: ""))
        panels.context.draftFiles = FakeFiles()
        let changes = try #require(panels.entry(.changes) as? FakePanel)
        let files = try #require(panels.entry(.files) as? FakePanel)
        changes.context.open(.files, item: "src/main.py:12")
        #expect(panels.current == .files)
        #expect(files.items == ["src/main.py:12"])
        panels.update(policy: policy(allowed: [.changes]))
        #expect(panels.current == nil)
        #expect(panels.context.draftFiles == nil)
        #expect(panels.entry(.changes) === changes)
    }

    @Test func aFileOpensOnlyInItsOwnFolder() throws {
        let panels = fakePanels()
        panels.update(policy: policy())
        let files = try #require(panels.entry(.files) as? FakePanel)
        let context = panels.context
        // Nobody knows the folder, so only the panel opens.
        context.open(.files, item: "a")
        #expect(panels.current == .files)
        #expect(files.items.isEmpty)
        // An older computer does not say where the chat works in the approved folder.
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f2"))
        context.open(.files, item: "a")
        #expect(files.items.isEmpty)
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f2", folderPath: "app"))
        context.open(.files, item: "b")
        context.open(.files, item: "c", in: "f1")
        // The person did not approve this folder, or took it back.
        context.open(.files, item: "d", in: "f3")
        #expect(files.items == ["b", "c"])
        #expect(files.folderIDs == [nil, "f1"])
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f3", folderPath: ""))
        context.open(.files, item: "e")
        #expect(files.items == ["b", "c"])
    }

    @Test func aPanelHearsOnlyTheChangesThatItCanUse() throws {
        let panels = fakePanels()
        panels.update(policy: policy())
        let tasks = try #require(panels.entry(.tasks) as? FakePanel)
        #expect(tasks.changes == 1)
        panels.update(connection: .connected)
        panels.update(connection: .connected)
        #expect(tasks.changes == 2)
        var status = ComputerChatStatus(mode: .supervised, turnID: "t1")
        panels.update(status: status)
        #expect(tasks.changes == 3)
        status.answeredBy = ["a": "b"]
        panels.update(status: status)
        #expect(tasks.changes == 3)
        #expect(tasks.context.status == status)
        panels.update(hasConsent: false)
        #expect(tasks.changes == 4)
        status.folderID = "f1"
        panels.update(status: status)
        #expect(tasks.changes == 5)
        #expect(tasks.context.folderID == "f1")
        status.folderPath = "app"
        panels.update(status: status)
        #expect(tasks.changes == 6)
        #expect(tasks.context.folderPath == "app")
        status.title = "Fix the login"
        panels.update(status: status)
        #expect(tasks.changes == 7)
        #expect(tasks.context.title == "Fix the login")
        // Another phone changed only one of these.
        for (index, settings) in [
            ComputerChatStatus.Settings(model: "m"), .init(model: "m", effort: "low"),
            .init(model: "m", effort: "low", isFast: true),
            .init(model: "m", effort: "low", isFast: true, isPlanning: true),
        ].enumerated() {
            status.settings = settings
            panels.update(status: status)
            #expect(tasks.changes == 8 + index)
        }
        tasks.badge = 2
        (panels.entry(.changes) as? FakePanel)?.badge = 1
        #expect(panels.badge == 3)
    }

    @Test func eachPanelHasAStub() {
        let stubs = ComputerPanels(context: context)
        stubs.update(policy: policy())
        #expect(stubs.visible == ComputerPanel.allCases)
        #expect(stubs.badge == 0)
        #expect(stubs.entry(.controls) is ComputerControlsEntry)
        #expect(stubs.entry(.changes) is ComputerChangesEntry)
        #expect(stubs.entry(.tasks) is ComputerTasksEntry)
        #expect(stubs.entry(.attachments) is ComputerAttachmentsEntry)
        #expect(stubs.entry(.terminal) is ComputerTerminalEntry)
        #expect(stubs.entry(.files) is ComputerFilesEntry)
        #expect(stubs.entry(.git) is ComputerGitEntry)
    }

    @Test func aLockedPanelSaysWhy() {
        #expect(UnlockFailure.cancelled.lockedTextKey == "mobile.computers.locked.text")
        #expect(UnlockFailure.noPasscode.lockedTextKey == "mobile.computers.locked.no_passcode")
    }
}
