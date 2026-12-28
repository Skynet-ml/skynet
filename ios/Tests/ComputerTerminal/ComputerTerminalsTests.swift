import SkynetCore
import Testing
import UIKit

@testable import Skynet

@MainActor
@Suite struct ComputerTerminalsTests {
    private let computer = FakeTerminalComputer()
    private let confirming = FakeTerminalConfirming()
    private let notifications = NotificationCenter()
    private let terminals: ComputerTerminals
    private let folder = ComputerPolicy.Folder(id: "folder-1", name: "app")

    init() {
        terminals = ComputerTerminals(
            computerName: "Studio", commands: computer, confirming: confirming, notifications: notifications,
            makeScreen: { FakeTerminalScreen() })
        terminals.limitsChanged(policy())
    }

    private func policy(allowed: Bool = true, supported: Bool = true) -> ComputerPolicy {
        ComputerPolicy(
            highestMode: .supervised, supportedGroups: supported ? [.terminal] : [],
            allowedGroups: allowed ? [.terminal] : [], folders: [.init(id: "folder-1", name: "app")])
    }

    private func isList(_ command: FakeTerminalComputer.Command) -> Bool { command == .list }
    private func isStart(_ command: FakeTerminalComputer.Command) -> Bool { if case .start = command { true } else { false } }

    @Test func showsOnlyWhenTheComputerSupportsAndAllowsIt() async {
        #expect(terminals.isAllowed && terminals.folders == [folder])
        for limits in [policy(allowed: false), policy(supported: false), nil] {
            terminals.limitsChanged(limits)
            #expect(!terminals.isAllowed && terminals.folders.isEmpty && !terminals.canStart)
            await terminals.load()
            await terminals.start(in: folder)
            await terminals.resume(.init(id: "t1", folderName: "app"))
        }
        #expect(computer.commands.isEmpty && confirming.asked.isEmpty && terminals.current == nil)
    }

    @Test func listsTheTerminalsAndStartsAtMostTwo() async {
        computer.terminals = [.init(id: "t1", folderName: "app")]
        await terminals.load()
        #expect(terminals.running == computer.terminals && terminals.canStart && confirming.asked == [.list])
        computer.terminals.append(.init(id: "t2", folderName: "app"))
        await terminals.load()
        #expect(!terminals.canStart)
        await terminals.start(in: folder)
        #expect(computer.commands == [.list, .list] && terminals.current == nil)
    }

    @Test func aFailedLoadKeepsTheList() async {
        computer.terminals = [.init(id: "t1", folderName: "app")]
        await terminals.load()
        computer.fail(ComputerTerminalError.notSent, isList)
        await terminals.load()
        #expect(terminals.running?.count == 1 && terminals.problem == .notSent)
        await terminals.load()
        #expect(terminals.problem == nil)
    }

    @Test func onlyTheNewestListCounts() async {
        computer.holds = isList
        let old = Task { await terminals.load() }
        await waitUntil { computer.heldCommands.count == 1 }
        computer.terminals = [.init(id: "t1", folderName: "app")]
        computer.holds = { _ in false }
        await terminals.load()
        computer.answer()
        await old.value
        #expect(terminals.running?.count == 1)
    }

    @Test func aListThatArrivesAfterTheSwitchWentOffDoesNotShow() async {
        computer.holds = isList
        let load = Task { await terminals.load() }
        await waitUntil { computer.heldCommands.count == 1 }
        terminals.limitsChanged(policy(allowed: false))
        computer.answer()
        await load.value
        #expect(terminals.running == nil)
    }

    @Test func anEndAfterALostStartKeepsTheTerminalOnTheScreen() async {
        computer.fail(ComputerTerminalError.answerLost, isStart)
        await terminals.start(in: folder)
        await terminals.endCurrent()
        #expect(terminals.current?.state == .failed(.answerLost))
        // The list shows if the shell runs.
        computer.terminals = [.init(id: "t1", folderName: "app")]
        await terminals.leaveCurrent()
        #expect(terminals.current == nil && terminals.running?.count == 1)
    }

    @Test func aLockDuringFaceIDReadsNothing() async {
        confirming.onConfirm = { [terminals] in terminals.phoneLocked() }
        await terminals.load()
        #expect(computer.commands.isEmpty && terminals.running == nil)
    }

    @Test func startsLeavesAndResumes() async {
        await terminals.load()
        await terminals.start(in: folder)
        #expect(terminals.current?.state == .running && !terminals.canStart)
        await terminals.leaveCurrent()
        #expect(terminals.current == nil && terminals.running?.map(\.id) == ["t1"])
        await terminals.resume(terminals.running![0])
        #expect(terminals.current?.folderName == "app" && confirming.asked.filter { $0 == .open }.count == 2)
        await terminals.endCurrent()
        #expect(terminals.current == nil && terminals.running?.isEmpty == true)
    }

    @Test func aTerminalThatDidNotEndStaysOnTheScreen() async {
        await terminals.start(in: folder)
        computer.fail(ComputerTerminalError.notSent) { if case .end = $0 { true } else { false } }
        await terminals.endCurrent()
        #expect(terminals.current?.notice == .notSent)
    }

    @Test func aTerminalThatDidNotEndDuringItsStartStaysOnTheScreen() async {
        computer.holds = isStart
        computer.fail(ComputerTerminalError.notSent) { if case .end = $0 { true } else { false } }
        let start = Task { await terminals.start(in: folder) }
        await waitUntil { computer.heldCommands.count == 1 }
        let ending = Task { await terminals.endCurrent() }
        await settleTasks()
        computer.answer()
        await start.value
        await ending.value
        #expect(terminals.current?.notice == .notSent && terminals.current?.state == .running)
        await terminals.endCurrent()
        #expect(terminals.current == nil && terminals.running?.isEmpty == true)
    }

    @Test func aTerminalThatStartsAfterThePersonLeftIsInTheList() async {
        computer.holds = isStart
        let start = Task { await terminals.start(in: folder) }
        await waitUntil { computer.heldCommands.count == 1 }
        computer.terminals = []
        await terminals.leaveCurrent()
        #expect(terminals.current == nil && terminals.running?.isEmpty == true)
        computer.terminals = [.init(id: "t1", folderName: "app")]
        computer.answer()
        await start.value
        #expect(terminals.running?.map(\.id) == ["t1"])
    }

    @Test func theSwitchEndsTheOpenTerminalAndClearsIt() async {
        await terminals.load()
        await terminals.start(in: folder)
        let terminal = terminals.current
        terminals.limitsChanged(policy(allowed: false))
        #expect(terminal?.state == .ended(.switchedOff) && terminals.running == nil)
        await terminals.leaveCurrent()
        #expect(terminals.current == nil)
    }

    @Test func aListThatIsNotAllowedClosesThePanel() async {
        await terminals.start(in: folder)
        computer.fail(ComputerTerminalError.refused(.notAllowed), isList)
        await terminals.load()
        #expect(!terminals.isAllowed && terminals.running == nil && terminals.current?.state == .ended(.switchedOff))
    }

    @Test func aPasteThatIsCutEndsWhenThePersonComesBackAndNotInAnotherTerminal() async throws {
        await terminals.start(in: folder)
        await waitUntil { computer.reads.count == 1 }
        computer.reload("$ ")
        let first = try #require(terminals.current)
        let screen = try #require(first.screen as? FakeTerminalScreen)
        await waitUntil { screen.text == "$ " }
        screen.usesBracketedPaste = true
        computer.holds = { if case .send = $0 { true } else { false } }
        first.paste(String(repeating: "a", count: 40_000))
        await waitUntil { !computer.heldCommands.isEmpty }
        computer.holds = { _ in false }
        await terminals.leaveCurrent()
        computer.answer()
        await settleTasks()
        #expect(computer.sent.count == 1)

        await terminals.start(in: folder)
        await reloadCurrent(reads: 2)
        await terminals.leaveCurrent()
        #expect(computer.sent.count == 1)

        await terminals.resume(.init(id: "t1", folderName: "app"))
        await reloadCurrent(reads: 3)
        await waitUntil { computer.sent.count == 2 }
        #expect(computer.sent.last == Array("\u{1B}[201~".utf8))
        await terminals.leaveCurrent()

        await terminals.resume(.init(id: "t1", folderName: "app"))
        await reloadCurrent(reads: 4)
        #expect(computer.sent.count == 2)
    }

    /// The program in the terminal has bracketed paste on.
    private func reloadCurrent(reads: Int) async {
        await waitUntil { computer.reads.count == reads }
        (terminals.current?.screen as? FakeTerminalScreen)?.usesBracketedPaste = true
        computer.reload("$ ")
        await settleTasks()
    }

    @Test(arguments: [
        UIApplication.didEnterBackgroundNotification, UIApplication.protectedDataWillBecomeUnavailableNotification,
    ])
    func theBackgroundAndThePhoneLockLockTheOpenTerminal(notice: Notification.Name) async throws {
        await terminals.start(in: folder)
        await reloadCurrent(reads: 1)
        let terminal = try #require(terminals.current)
        #expect(terminal.canType)
        notifications.post(name: notice, object: nil)
        #expect(terminal.lock == .phoneLocked && !terminal.canType)
        terminal.typed(Array("a".utf8))
        await settleTasks()
        #expect(computer.sent.isEmpty && computer.terminals.map(\.id) == ["t1"])
        await terminal.open()
        #expect(terminal.lock == nil && terminal.canType && confirming.asked == [.open, .open])
    }

    @Test func aMoveToInactiveDoesNotLockTheTerminal() async {
        await terminals.start(in: folder)
        notifications.post(name: UIApplication.willResignActiveNotification, object: nil)
        #expect(terminals.current?.lock == nil && terminals.current?.canType == true)
    }

    /// The Face ID of a start also covers its answer, so the lock must stay.
    @Test func theBackgroundDuringTheStartKeepsTheLock() async {
        computer.holds = isStart
        let start = Task { await terminals.start(in: folder) }
        await waitUntil { computer.heldCommands.count == 1 }
        notifications.post(name: UIApplication.didEnterBackgroundNotification, object: nil)
        computer.answer()
        await start.value
        #expect(terminals.current?.lock == .phoneLocked && terminals.current?.canType == false)
    }

    @Test func theBackgroundDoesNotStopALoadOfTheList() async {
        computer.holds = isList
        computer.terminals = [.init(id: "t1", folderName: "app")]
        let load = Task { await terminals.load() }
        await waitUntil { computer.heldCommands.count == 1 }
        notifications.post(name: UIApplication.didEnterBackgroundNotification, object: nil)
        computer.answer()
        await load.value
        #expect(terminals.running?.map(\.id) == ["t1"])
    }
}
