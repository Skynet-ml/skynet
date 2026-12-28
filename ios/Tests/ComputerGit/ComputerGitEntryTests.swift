import SkynetCore
import Testing

@testable import Skynet

@MainActor
@Suite struct ComputerGitEntryTests {
    private let world = World()
    private let panels: ComputerPanels
    private let relay = FakeGitRelay()

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true))
        allow([.git])
    }

    private func allow(_ groups: Set<ComputerCommandGroup>) {
        panels.update(
            policy: ComputerPolicy(highestMode: .supervised, supportedGroups: groups, allowedGroups: groups))
    }

    private func entry() throws -> ComputerGitEntry { try #require(panels.entry(.git) as? ComputerGitEntry) }

    @Test func aClosedPanelAndNoConnectionAskForNoFaceID() async throws {
        let git = try entry().git
        #expect(git.isAllowed)
        await git.load()
        #expect(git.statusProblem == .notSent)
        panels.update(connection: .connected)
        panels.update(status: ComputerChatStatus(mode: .supervised, turnID: "t1"))
        #expect(world.key.questions == 0)
    }

    @Test func aCancelLocksThePanelAndOneAnswerOpensAllReads() async throws {
        panels.update(connection: .connected)
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        let git = try entry().git
        world.key.error = .cancelled
        await git.load()
        #expect(git.isLocked)
        world.key.error = nil
        await git.load()
        await git.loadBranches()
        await git.showDiff(of: "a.py")
        #expect(world.key.questions == 2 && !git.isLocked)
        #expect(relay.types == [.gitStatus, .gitReadPullRequest, .gitStatus, .gitBranches, .gitDiff])
        #expect(git.status?.folderID == "f1" && git.branches == ["fix/login"])
        #expect(git.openDiff?.diff?.text == "+a")
    }

    @Test func aPermissionThatEndsDuringFaceIDHidesThePanel() async throws {
        panels.update(connection: .connected)
        let git = try entry().git
        world.key.during = { allow([.files]) }
        await git.load()
        #expect(!git.isAllowed && git.status == nil)
        #expect(panels.entry(.git) == nil)
    }

    @Test func aFileOfADiffOpensInTheFilesPanel() async throws {
        panels.update(connection: .connected)
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        try await entry().git.load()
        // The paths of the status start in the repository, and the files panel reads from the approved folder.
        #expect(try openedFiles("Makefile") == ["./apps/web/Makefile"])
    }

    @Test func aFileOpensOnlyWhenTheComputerSaidWhereTheRepositoryIs() async throws {
        panels.update(connection: .connected)
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        relay.answers[.gitStatus] = FakeGitRelay.status.replacing(#""folder_path": "apps/web","#, with: "")
        try await entry().git.load()
        #expect(try entry().git.status != nil && openedFiles("Makefile") == [])
    }

    /// Opens a file of the Git panel, and gives what the files panel gets.
    private func openedFiles(_ path: String) throws -> [String]? {
        let entry = try entry()
        let files = ComputerPanels(context: panels.context) { FakePanel(context: $1) }
        let groups: Set<ComputerCommandGroup> = [.files]
        files.update(
            policy: ComputerPolicy(
                highestMode: .auto, supportedGroups: groups, allowedGroups: groups,
                folders: [.init(id: "f1", name: "web")]))
        entry.openFile(path)
        #expect(files.current == .files)
        return (files.entry(.files) as? FakePanel)?.items
    }
}
