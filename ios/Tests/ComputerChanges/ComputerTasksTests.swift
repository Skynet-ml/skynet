import Foundation
import Testing

@testable import Skynet

@MainActor
private final class FakeComputer: ComputerTasksControlling {
    var tasks: [ComputerTask] = []
    var listError: ComputerTasksError?
    var stopError: ComputerTasksError?
    /// The list after a failed stop.
    var nextTasks: [ComputerTask]?
    var holdsStop = false
    private(set) var stopped: [String] = []
    private var waiting: CheckedContinuation<Void, Never>?

    func list() async throws -> ComputerTaskList {
        if let listError { throw listError }
        return ComputerTaskList(tasks: tasks, isCut: false)
    }

    func stop(_ id: String) async throws -> ComputerTask.State {
        stopped.append(id)
        if holdsStop { await withCheckedContinuation { waiting = $0 } }
        if let stopError {
            nextTasks.map { tasks = $0 }
            throw stopError
        }
        end(id, .stopped)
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
        #expect(tasks.stopFailures == ["dev": failure] && tasks.unlistedTask?.id == "dev")
        await tasks.load()
        #expect(tasks.unlistedTask?.id == "dev")

        tasks.askToStop(task("sub"))
        #expect(tasks.stopFailures.isEmpty && tasks.unlistedTask == nil)
    }

    @Test(arguments: ["not_found", "not_confirmed", "cannot_stop"])
    func aTaskThatEndedMeanwhileShowsItsEnd(code: String) async {
        await tasks.load()
        computer.stopError = .refused(code)
        computer.nextTasks = [task("dev", .command, .failed)]
        await tasks.stop(task("dev"))

        #expect(tasks.list?.tasks.map(\.state) == [.failed])
        #expect(tasks.stopFailures.isEmpty && tasks.unlistedTask == nil)
    }

    @Test func offlineKeepsTheLastList() async {
        await tasks.load()
        computer.listError = .connectionLost
        await tasks.load()
        #expect(tasks.isListOld && tasks.list?.tasks.count == 4)
        computer.listError = nil
        await tasks.load()
        #expect(!tasks.isListOld)
    }
}
