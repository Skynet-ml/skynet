import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// Answers each command as the bridge of the computer does.
private actor FakeRelay: ComputerRelay {
    static let row =
        #"{"path":"new.py","old_path":"old.py","change":"renamed","added_lines":2,"deleted_lines":1,"hidden":false}"#
    static let logo =
        #"{"path":"a.png","change":"modified","added_lines":0,"deleted_lines":0,"hidden":false,"note":"binary"}"#
    static let hidden = #"{"path":"","change":"modified","added_lines":0,"deleted_lines":0,"hidden":true}"#
    static let answers: [RemoteCommandType: String] = [
        .changesList: #"{"files":[\#(row),\#(logo),\#(hidden)],"truncated":true}"#,
        .changesDiff: #"{"diff":"@@ -1 +1,2 @@\n+שלום","truncated":true,"file":\#(row)}"#,
        .tasksList: #"""
            {"tasks":[
            {"task_id":"t1","kind":"subagent","title":"Explore","state":"running","stoppable":true,
             "started_at":1700000000000,"last_line":"שלום"},
            {"task_id":"t2","kind":"other","title":"","state":"lost","stoppable":false}],"truncated":true}
            """#,
        .tasksStop: #"{"state":"done"}"#,
    ]

    private(set) var sent: [RemoteCommandType] = []
    private var failure: RelayFailure?
    private var text: String?

    func fail(_ failure: RelayFailure?) { self.failure = failure }
    func answer(_ text: String) { self.text = text }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        sent.append(command.type)
        if let failure { throw failure }
        return Data((text ?? Self.answers[command.type] ?? "").utf8)
    }

    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}

@MainActor
@Suite struct ComputerChangesEntryTests {
    private let world = World()
    private let relay = FakeRelay()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true))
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
        #expect(await relay.sent.isEmpty)
    }

    @Test func theChangesOfTheComputerShow() async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        await entry.changes.load()
        let list = try #require(entry.changes.list)
        #expect(
            list.files == [
                ComputerChangedFile(path: "new.py", oldPath: "old.py", change: .renamed, added: 2, removed: 1),
                ComputerChangedFile(path: "a.png", change: .edited, added: 0, removed: 0, note: .binary),
            ])
        #expect(list.hidden == 1 && list.isCut)

        await entry.changes.open("new.py")
        #expect(entry.changes.diff?.text == "@@ -1 +1,2 @@\n+שלום" && entry.changes.diff?.isCut == true)
        #expect(entry.changes.diff?.file == list.files[0])
        #expect(await relay.sent == [.changesList, .changesDiff])
    }

    @Test func theTasksOfTheComputerShowAndOneStops() async throws {
        panels.update(connection: .connected)
        let (_, entry) = try entries()
        await entry.tasks.load()
        let list = try #require(entry.tasks.list)
        #expect(
            list.tasks == [
                ComputerTask(
                    id: "t1", kind: .subagent, name: "Explore", state: .running,
                    startedAt: Date(timeIntervalSince1970: 1_700_000_000), lastLine: "שלום", canStop: true),
                ComputerTask(id: "t2", kind: .command, name: "", state: .lost, lastLine: "", canStop: false),
            ])
        #expect(list.isCut && entry.badge == 1)

        await entry.tasks.stop(list.tasks[0])
        #expect(entry.tasks.list?.tasks[0].state == .done && entry.badge == 0)
        #expect(await relay.sent == [.tasksList, .tasksStop, .tasksList])
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "not_allowed", reason: "private"), ComputerChanges.Failure.notAllowed),
        (.refused(code: "not_found"), .notFound), (.refused(code: "limit"), .other),
        (.locked, .locked(.cancelled)), (.answerLost, .offline), (.offline, .offline),
    ])
    func aFailedReadSaysWhy(_ failure: RelayFailure, _ shown: ComputerChanges.Failure) async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        await relay.fail(failure)
        await entry.changes.open("a.py")
        #expect(entry.changes.diffFailure == shown && entry.changes.diff == nil)
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "failed", reason: "cannot_stop"), ComputerTasks.StopFailure.cannotStop),
        (.refused(code: "failed", reason: "not_confirmed"), .notConfirmed),
        (.refused(code: "not_found"), .notFound), (.answerLost, .notKnown), (.locked, .locked(.cancelled)),
    ])
    func aFailedStopSaysWhy(_ failure: RelayFailure, _ shown: ComputerTasks.StopFailure) async throws {
        panels.update(connection: .connected)
        let (_, entry) = try entries()
        await entry.tasks.load()
        let task = try #require(entry.tasks.list?.tasks.first)
        await relay.fail(failure)
        await entry.tasks.stop(task)
        #expect(entry.tasks.stopFailures["t1"] == shown)
    }

    @Test func anAnswerThatThePhoneCannotReadIsNoList() async throws {
        panels.update(connection: .connected)
        let (changes, tasks) = try entries()
        await relay.answer(#"{"files":[{"path":"a.py"}]}"#)
        await changes.changes.load()
        await tasks.tasks.load()
        #expect(changes.changes.list == nil && changes.changes.listFailure == .other)
        #expect(tasks.tasks.list == nil && tasks.tasks.listFailure == .offline)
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
        #expect(changes.changes.listFailure == nil && tasks.tasks.listFailure == nil)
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
        await eventually("the tasks load") { tasks.badge == 1 }
        #expect(world.key.questions == 1)
    }

    @Test func aPermissionThatEndsDuringFaceIDSendsNothing() async throws {
        panels.update(connection: .connected)
        let (changes, _) = try entries()
        world.key.during = { allow([.tasks]) }
        await changes.changes.load()
        #expect(changes.changes.listFailure == .notAllowed)
        #expect(await relay.sent.isEmpty)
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
        let file = ComputerChangedFile(path: "Makefile", change: .edited, added: 1, removed: 0)
        changes.openFile(ComputerFileDiff(file: file, text: "@@ -8,2 +9,3 @@\n a\n+b\n c", isCut: false))
        changes.openFile(ComputerFileDiff(file: file, text: "", isCut: false))
        #expect(files.current == .files)
        #expect((files.entry(.files) as? FakePanel)?.items == ["./Makefile:10", "./Makefile"])
    }

    @Test(arguments: [
        ("@@ -0,0 +1 @@\n+a", 1), ("@@ -4,3 +4,2 @@\n a\n-b\n c", 5), ("@@ -1 +1 @@\r\n-a\r\n+b\r\n", 1),
        ("@@ -1,2 +0,0 @@\n-a\n-b", nil), ("@@ -1 +1 @@\n a", nil), ("no hunk", nil),
    ] as [(String, Int?)])
    func aDiffNamesItsFirstChangedLine(_ text: String, _ line: Int?) {
        let file = ComputerChangedFile(path: "a", change: .edited, added: 0, removed: 0)
        #expect(ComputerFileDiff(file: file, text: text, isCut: false).firstChangedLine == line)
    }
}
