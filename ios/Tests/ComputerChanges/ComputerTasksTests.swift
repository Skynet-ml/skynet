import Foundation
import Testing

@testable import Skynet

@MainActor
private final class FakeComputer: ComputerTasksControlling {
    var tasks: [ComputerTask] = []
    var listError: ComputerTasksError?
    var isKeyClosed = false
    var stopError: ComputerTasksError?
    /// The list after a failed stop.
    var nextTasks: [ComputerTask]?
    var holdsStop = false
    /// The computer stops a task, but its next lists still say that it runs.
    var tellsEndLate = false
    /// Each list waits for `releaseList`, with the tasks of its start.
    var holdsLists = false
    private var lists: [CheckedContinuation<Void, Never>] = []
    private(set) var stopped: [String] = []
    private(set) var loads = 0
    private var waiting: CheckedContinuation<Void, Never>?

    func list(asks: Bool) async throws -> ComputerTaskList {
        loads += 1
        if !asks, isKeyClosed { throw ComputerTasksError.keyClosed }
        let answer = ComputerTaskList(tasks: tasks, isCut: false)
        if holdsLists { await withCheckedContinuation { lists.append($0) } }
        if let listError { throw listError }
        return answer
    }

    func waitForLists(_ count: Int) async {
        while lists.count < count { await Task.yield() }
    }

    func releaseList(_ index: Int) { lists[index].resume() }

    func stop(_ id: String) async throws -> ComputerTask.State {
        stopped.append(id)
        if holdsStop { await withCheckedContinuation { waiting = $0 } }
        if let stopError {
            nextTasks.map { tasks = $0 }
            throw stopError
        }
        if !tellsEndLate { end(id, .stopped) }
        return .stopped
    }

    func end(_ id: String, _ state: ComputerTask.State) {
        for index in tasks.indices where tasks[index].id == id {
            tasks[index].state = state
            tasks[index].canStop = false
        }
    }

    func waitUntilHeld() async {
        while waiting == nil { await Task.yield() }
    }

    func release() {
        waiting?.resume()
        waiting = nil
    }
}

private func task(
    _ id: String, _ kind: ComputerTask.Kind = .command, _ state: ComputerTask.State = .running, canStop: Bool = true
) -> ComputerTask {
    ComputerTask(id: id, kind: kind, name: id, state: state, lastLine: "", canStop: canStop && state == .running)
}

@MainActor
@Suite struct ComputerTasksTests {
    private let computer = FakeComputer()
    private let tasks: ComputerTasks

    init() {
        tasks = ComputerTasks(computer: computer)
        computer.tasks = [task("sub", .subagent), task("dev"), task("fixed", canStop: false), task("old", .command, .done)]
    }

    @Test func countsTheRunningTasksForTheButton() async {
        #expect(tasks.runningCount == 0)
        await tasks.load()
        #expect(tasks.runningCount == 3)
        computer.end("dev", .failed)
        await tasks.load()
        #expect(tasks.runningCount == 2)
    }

    @Test func stopsOnlyTheTaskThatThePersonConfirmed() async {
        await tasks.load()
        tasks.askToStop(task("dev"))
        #expect(tasks.toConfirm?.id == "dev" && computer.stopped.isEmpty)
        tasks.keepRunning()
        #expect(tasks.toConfirm == nil && computer.stopped.isEmpty)

        tasks.askToStop(task("dev"))
        await tasks.stop(task("dev"))
        #expect(computer.stopped == ["dev"] && tasks.toConfirm == nil && tasks.stopping.isEmpty)
        #expect(tasks.list?.tasks.map(\.state) == [.running, .stopped, .running, .done])
        #expect(tasks.runningCount == 2)
    }

    @Test func asksNothingForATaskThatCannotStop() async {
        await tasks.load()
        for id in ["fixed", "old", "unknown"] {
            tasks.askToStop(task(id))
            #expect(tasks.toConfirm == nil)
            await tasks.stop(task(id))
        }
        #expect(computer.stopped.isEmpty)
    }

    @Test func theConfirmationClosesWhenTheTaskEnds() async {
        await tasks.load()
        tasks.askToStop(task("dev"))
        await tasks.load()
        #expect(tasks.toConfirm?.id == "dev")
        computer.end("dev", .done)
        await tasks.load()
        #expect(tasks.toConfirm == nil)
        await tasks.stop(task("dev"))
        #expect(computer.stopped.isEmpty)
    }

    @Test func aSecondStopWaitsForTheFirst() async {
        await tasks.load()
        computer.holdsStop = true
        let first = Task { await tasks.stop(task("dev")) }
        await computer.waitUntilHeld()
        #expect(tasks.stopping == ["dev"])
        await tasks.stop(task("dev"))
        tasks.askToStop(task("dev"))
        #expect(tasks.toConfirm == nil)
        computer.release()
        await first.value
        #expect(computer.stopped == ["dev"] && tasks.stopping.isEmpty)
    }

    @Test(arguments: [
        (ComputerTasksError.connectionLost, ComputerTasks.StopFailure.notKnown),
        (.refused("not_confirmed"), .notConfirmed), (.refused("cannot_stop"), .cannotStop),
        (.refused("not_found"), .notFound), (.refused("new_code"), .other),
    ])
    func aFailedStopNeverSaysStopped(error: ComputerTasksError, failure: ComputerTasks.StopFailure) async {
        await tasks.load()
        computer.stopError = error
        await tasks.stop(task("dev"))
        #expect(tasks.stopFailures == ["dev": failure] && tasks.runningCount == 3)

        computer.end("dev", .done)
        await tasks.load()
        #expect(tasks.stopFailures.isEmpty)
    }

    @Test func theReasonStaysWhenTheComputerSaysThatTheTaskCannotStop() async {
        await tasks.load()
        computer.stopError = .refused("cannot_stop")
        computer.nextTasks = [task("dev", canStop: false)]
        await tasks.stop(task("dev"))
        #expect(tasks.list?.tasks == [task("dev", canStop: false)])
        #expect(tasks.stopFailures == ["dev": .cannotStop])
        await tasks.load()
        #expect(tasks.stopFailures == ["dev": .cannotStop])

        computer.end("dev", .done)
        await tasks.load()
        #expect(tasks.stopFailures.isEmpty)
    }

    @Test(arguments: [
        (ComputerTasksError.refused("not_found"), ComputerTasks.StopFailure.notFound),
        (.refused("not_confirmed"), .notConfirmed), (.connectionLost, .notKnown),
    ])
    func theReasonStaysWhenTheTaskLeavesTheList(
        error: ComputerTasksError, failure: ComputerTasks.StopFailure
    ) async {
        await tasks.load()
        computer.stopError = error
        computer.nextTasks = [task("sub", .subagent)]
        await tasks.stop(task("dev"))
        #expect(tasks.stopFailures == ["dev": failure] && tasks.unlistedTasks.map(\.id) == ["dev"])
        await tasks.load()
        #expect(tasks.unlistedTasks.map(\.id) == ["dev"])

        tasks.askToStop(task("sub"))
        #expect(tasks.stopFailures.isEmpty && tasks.unlistedTasks.isEmpty)
    }

    @Test(arguments: ["not_found", "not_confirmed", "cannot_stop"])
    func aTaskThatEndedMeanwhileShowsItsEnd(code: String) async {
        await tasks.load()
        computer.stopError = .refused(code)
        computer.nextTasks = [task("dev", .command, .failed)]
        await tasks.stop(task("dev"))

        #expect(tasks.list?.tasks.map(\.state) == [.failed])
        #expect(tasks.stopFailures.isEmpty && tasks.unlistedTasks.isEmpty)
    }

    @Test func offlineKeepsTheLastList() async {
        await tasks.load()
        computer.listError = .connectionLost
        await tasks.load()
        #expect(tasks.listFailure == .offline && tasks.list?.tasks.count == 4)
        computer.listError = nil
        await tasks.load()
        #expect(tasks.listFailure == nil)
    }

    @Test func aRefusedListTakesTheTasksAway() async {
        await tasks.load()
        tasks.askToStop(task("dev"))
        computer.listError = .refused("not_allowed")
        await tasks.load()
        #expect(tasks.listFailure == .other && tasks.list == nil)
        #expect(tasks.runningCount == 0 && tasks.toConfirm == nil)
    }

    @Test func aClosedKeyHidesTheListAndTheCount() async {
        await tasks.load()
        tasks.askToStop(task("dev"))
        computer.listError = .locked(.cancelled)
        await tasks.load()
        #expect(tasks.list == nil && tasks.listFailure == .locked(.cancelled))
        #expect(tasks.runningCount == 0 && tasks.toConfirm == nil)
    }

    @Test func aStopWithAClosedKeyDoesNotAskAgain() async {
        await tasks.load()
        computer.stopError = .locked(.noPasscode)
        let loads = computer.loads
        await tasks.stop(task("dev"))
        #expect(tasks.stopFailures == ["dev": .locked(.noPasscode)] && tasks.stopping.isEmpty)
        #expect(computer.loads == loads && tasks.runningCount == 3)
    }

    @Test func eachFailedStopKeepsItsReason() async {
        await tasks.load()
        computer.stopError = .refused("not_found")
        await tasks.stop(task("sub", .subagent))
        computer.nextTasks = []
        await tasks.stop(task("dev"))
        #expect(tasks.unlistedTasks.map(\.id) == ["dev", "sub"])
    }

    @Test func aStoppedTaskNeverRunsAgainInALateList() async {
        await tasks.load()
        computer.tellsEndLate = true
        await tasks.stop(task("dev"))
        #expect(tasks.runningCount == 2)
        tasks.askToStop(task("dev"))
        #expect(tasks.toConfirm == nil)

        computer.end("dev", .failed)
        await tasks.load()
        #expect(tasks.list?.tasks[1].state == .failed)
    }

    @Test(arguments: [true, false])
    func anAnswerFromBeforeTheKeyClosedIsOld(staysClosed: Bool) async {
        computer.tasks = []
        computer.holdsLists = true
        let first = Task { await tasks.load() }
        await computer.waitForLists(1)
        computer.isKeyClosed = true
        await tasks.load(asks: false)
        #expect(!tasks.isPaused)
        computer.tasks = [task("dev")]
        computer.holdsLists = false
        computer.isKeyClosed = staysClosed
        computer.releaseList(0)
        await first.value
        #expect(tasks.isPaused == staysClosed && tasks.runningCount == (staysClosed ? 0 : 1))
    }

    @Test func aReadAfterTheConnectionCameBackSaysOnlyThatTheKeyIsClosed() async {
        await tasks.load()
        computer.listError = .connectionLost
        await tasks.load()
        computer.isKeyClosed = true
        await tasks.load(asks: false)
        #expect(tasks.isPaused && tasks.listFailure == nil && tasks.runningCount == 3)
    }

    @Test func aSlowListShowsAndNeverReplacesANewerOne() async {
        computer.holdsLists = true
        let first = Task { await tasks.load() }
        await computer.waitForLists(1)
        computer.end("sub", .done)
        let second = Task { await tasks.load() }
        await computer.waitForLists(2)
        computer.end("dev", .done)
        let third = Task { await tasks.load() }
        await computer.waitForLists(3)

        computer.releaseList(0)
        await first.value
        #expect(tasks.runningCount == 3)
        computer.releaseList(2)
        await third.value
        computer.releaseList(1)
        await second.value
        #expect(tasks.runningCount == 1)
    }
}
