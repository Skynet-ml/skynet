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

    private var heldType: RemoteCommandType?
    private var held: [CheckedContinuation<Void, Never>] = []

    /// Each command of this type waits for `release`.
    func hold(_ type: RemoteCommandType) { heldType = type }
    func isHeld() -> Bool { !held.isEmpty }
    func release() {
        heldType = nil
        for command in held { command.resume() }
        held = []
    }

    func fail(_ failure: RelayFailure?) { self.failure = failure }
    func answer(_ text: String?) { self.text = text }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        sent.append(command.type)
        if command.type == heldType { await withCheckedContinuation { held.append($0) } }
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
        for _ in 0..<20 { await Task.yield() }
        let (entry, _) = try entries()
        await entry.changes.load()
        let list = try #require(entry.changes.list)
        #expect(
            list.files == [
                ComputerChangedFile(path: "new.py", oldPath: "old.py", change: .renamed, added: 2, removed: 1),
                ComputerChangedFile(path: "a.png", change: .edited, added: 0, removed: 0, note: .binary),
            ])
        #expect(list.hidden == 1 && list.isCut)
        // This is the answer of an older computer.
        #expect(!list.isCompared && list.limitsTextKey == "mobile.computer_changes.commands")

        await entry.changes.open("new.py")
        #expect(entry.changes.diff?.text == "@@ -1 +1,2 @@\n+שלום" && entry.changes.diff?.isCut == true)
        #expect(entry.changes.diff?.file == list.files[0])
        #expect(await relay.sent == [.changesList, .changesDiff])
    }

    @Test(arguments: [
        (#","compared":true"#, "mobile.computer_changes.compared"),
        (#","compared":false"#, "mobile.computer_changes.compared_partly"),
    ])
    func aFileWithNoKnownAuthorSaysSo(_ compared: String, _ limits: String) async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        let row =
            #"{"path":"built.js","change":"added","added_lines":0,"deleted_lines":0,"hidden":false,"note":"no_diff","during_turn":true}"#
        await relay.answer(#"{"files":[\#(row)],"truncated":false\#(compared)}"#)
        await entry.changes.load()
        let list = try #require(entry.changes.list)
        #expect(
            list.files == [
                ComputerChangedFile(path: "built.js", change: .added, added: 0, removed: 0, note: .duringTurn)
            ])
        #expect(list.limitsTextKey == limits)

        await relay.answer(#"{"diff":"","truncated":false,"file":\#(row)}"#)
        await entry.changes.open("built.js")
        #expect(entry.changes.diff?.file == list.files[0] && entry.changes.diff?.text == "")
    }

    @Test func theTasksOfTheComputerShowAndOneStops() async throws {
        panels.update(connection: .connected)
        for _ in 0..<20 { await Task.yield() }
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

    @Test func theListsFollowTheWorkOfARunningTurn() async throws {
        panels.update(connection: .connected)
        let (changes, tasks) = try entries()
        var status = ComputerChatStatus(mode: .supervised, turnID: "t1")
        panels.update(status: status)
        status.workChanges = 1
        panels.update(status: status)
        for _ in 0..<20 { await Task.yield() }
        #expect(world.key.questions == 0 && tasks.tasks.listFailure == nil)

        try await world.unlock.unlock(World.studio.id)
        await changes.changes.load()
        let before = await relay.sent.count
        for count in 2..<30 {
            status.workChanges = count
            panels.update(status: status)
        }
        await eventually("the count is new") { tasks.badge == 1 }
        try await Task.sleep(for: .seconds(2.5))
        // Many events at one time give the first read of each list, and at most one more.
        let sent = await relay.sent.dropFirst(before)
        #expect((1...2).contains(sent.count { $0 == .tasksList }))
        #expect((1...2).contains(sent.count { $0 == .changesList }))
        #expect(sent.allSatisfy { $0 == .tasksList || $0 == .changesList })
    }

    @Test func aKeyThatClosesDuringABackgroundReadAsksForNoFaceID() async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        await entry.changes.load()
        await entry.changes.open("new.py")
        let diff = try #require(entry.changes.diff)
        #expect(world.key.questions == 1)

        await relay.hold(.changesList)
        panels.update(status: ComputerChatStatus(mode: .supervised, workChanges: 1))
        while await !relay.isHeld() { await Task.yield() }
        world.unlock.lock()
        let row = FakeRelay.row.replacing(#""added_lines":2"#, with: #""added_lines":9"#)
        await relay.answer(#"{"files":[\#(row)],"truncated":false}"#)
        await relay.release()
        await eventually("the new list shows") { entry.changes.list?.files.first?.added == 9 }
        try await Task.sleep(for: .milliseconds(200))
        #expect(world.key.questions == 1)
        #expect(await relay.sent.count { $0 == .changesDiff } == 1)
        #expect(entry.changes.diff == diff && entry.changes.diffFailure == nil)
    }

    @Test func aBackgroundReadThatFindsTheKeyClosedKeepsTheList() async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        await entry.changes.load()
        await relay.hold(.changesList)
        panels.update(status: ComputerChatStatus(mode: .supervised, workChanges: 1))
        while await !relay.isHeld() { await Task.yield() }
        await relay.fail(.locked)
        await relay.release()
        try await Task.sleep(for: .milliseconds(200))
        #expect(entry.changes.list != nil && entry.changes.listFailure == nil && entry.changes.isPaused)
    }

    @Test func anEmptyTaskListSaysThatItIsOldAfterTheKeyCloses() async throws {
        panels.update(connection: .connected)
        let (_, entry) = try entries()
        await relay.answer(#"{"tasks":[]}"#)
        await entry.tasks.load()
        #expect(entry.tasks.list?.tasks.isEmpty == true && !entry.tasks.isPaused)
        world.unlock.lock()
        await relay.answer(nil)
        panels.update(status: ComputerChatStatus(mode: .supervised, workChanges: 1))
        await eventually("the panel says it") { entry.tasks.isPaused }
        #expect(entry.tasks.list?.tasks.isEmpty == true && world.key.questions == 1)

        await entry.tasks.load()
        #expect(!entry.tasks.isPaused && entry.badge == 1 && world.key.questions == 2)
    }

    @Test(arguments: [#"{"files":[],"truncated":false}"#, nil])
    func theChangesSayThatTheyAreOldAfterTheKeyCloses(_ answer: String?) async throws {
        panels.update(connection: .connected)
        let (entry, _) = try entries()
        await relay.answer(answer)
        await entry.changes.load()
        await relay.answer(nil)
        if answer == nil { await entry.changes.open("new.py") }
        let (list, diff) = (entry.changes.list, entry.changes.diff)
        #expect(list != nil && (diff != nil) == (answer == nil) && !entry.changes.isPaused)
        world.unlock.lock()
        panels.update(status: ComputerChatStatus(mode: .supervised, workChanges: 1))
        await eventually("the panel says it") { entry.changes.isPaused }
        #expect(entry.changes.list == list && entry.changes.diff == diff && world.key.questions == 1)

        await entry.changes.load()
        #expect(!entry.changes.isPaused && entry.changes.list?.files.count == 2 && world.key.questions == 2)
    }

    @Test func aChangeDuringTheFirstReadIsNotLostWhenTheKeyCloses() async throws {
        panels.update(connection: .connected)
        let (changes, tasks) = try entries()
        try await world.unlock.unlock(World.studio.id)
        await relay.hold(.changesList)
        let load = Task { await changes.changes.load() }
        while await !relay.isHeld() { await Task.yield() }
        world.unlock.lock()
        panels.update(status: ComputerChatStatus(mode: .supervised, workChanges: 1))
        try await Task.sleep(for: .milliseconds(100))
        #expect(!changes.changes.isPaused && changes.changes.list == nil)
        await relay.release()
        await load.value
        #expect(changes.changes.isPaused && changes.changes.list != nil && world.key.questions == 1)
        #expect(tasks.tasks.listFailure == nil)
    }

    @Test func aRunningTaskSaysThatNothingReadsItAfterTheKeyCloses() async throws {
        panels.update(connection: .connected)
        let entry = ComputerTasksEntry(context: panels.context, interval: .milliseconds(20))
        await entry.tasks.load()
        #expect(entry.badge == 1 && !entry.tasks.isPaused)
        world.unlock.lock()
        await eventually("the panel says it") { entry.tasks.isPaused }
        #expect(entry.badge == 1 && world.key.questions == 1)
        await entry.tasks.load()
        #expect(!entry.tasks.isPaused && world.key.questions == 2)
    }

    @Test func aBackgroundReadThatFindsTheKeyClosedKeepsTheTasks() async throws {
        panels.update(connection: .connected)
        let entry = ComputerTasksEntry(context: panels.context, interval: .milliseconds(20))
        await entry.tasks.load()
        let list = try #require(entry.tasks.list)
        await relay.hold(.tasksList)
        while await !relay.isHeld() { await Task.yield() }
        await relay.fail(.locked)
        await relay.release()
        await eventually("the panel says it") { entry.tasks.isPaused }
        #expect(entry.tasks.list == list && entry.tasks.listFailure == nil && entry.badge == 1)

        // The count follows the computer again when the key is open.
        await relay.fail(nil)
        await eventually("the tasks load") { !entry.tasks.isPaused }
        #expect(entry.badge == 1 && world.key.questions == 1)
    }

    @Test func aKeyThatClosesDuringAStopAsksForNoFaceID() async throws {
        panels.update(connection: .connected)
        let (_, entry) = try entries()
        await entry.tasks.load()
        let task = try #require(entry.tasks.list?.tasks.first)
        await relay.hold(.tasksStop)
        let stop = Task { await entry.tasks.stop(task) }
        while await !relay.isHeld() { await Task.yield() }
        world.unlock.lock()
        await relay.release()
        await stop.value
        #expect(world.key.questions == 1)
        #expect(entry.tasks.list?.tasks.first?.state == .done && entry.tasks.listFailure == nil)
    }

    @Test func aTaskThatEndsAfterItsTurnStopsToRun() async throws {
        panels.update(connection: .connected)
        try await world.unlock.unlock(World.studio.id)
        let entry = ComputerTasksEntry(context: panels.context, interval: .milliseconds(20))
        await entry.tasks.load()
        #expect(entry.badge == 1)
        await relay.answer(
            #"{"tasks":[{"task_id":"t1","kind":"subagent","title":"","state":"done","stoppable":false}]}"#)
        await eventually("the task ended") { entry.badge == 0 }
        // Nothing runs, so nothing is read.
        try await Task.sleep(for: .seconds(1.2))
        let count = await relay.sent.count
        try await Task.sleep(for: .milliseconds(300))
        #expect(await relay.sent.count == count)
    }

    @Test func aPermissionThatEndsDuringFaceIDSendsNothing() async throws {
        panels.update(connection: .connected)
        let (changes, _) = try entries()
        world.key.during = { allow([.tasks]) }
        await changes.changes.load()
        #expect(changes.changes.listFailure == .notAllowed)
        // The tasks panel is still allowed, and it can read its count with the open key.
        #expect(await relay.sent.allSatisfy { $0 == .tasksList })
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
        files.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1", folderPath: ""))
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
