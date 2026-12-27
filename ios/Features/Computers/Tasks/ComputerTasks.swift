import Foundation
import Observation

/// The subagents and background commands of a computer chat.
@MainActor
@Observable
final class ComputerTasks {
    enum StopFailure: Equatable {
        case cannotStop
        case notConfirmed
        case notFound
        /// The answer got lost, so the task may still run.
        case notKnown
        case other

        fileprivate init(_ error: any Error) {
            self =
                switch error as? ComputerTasksError {
                case .connectionLost: .notKnown
                case .refused("cannot_stop"): .cannotStop
                case .refused("not_confirmed"): .notConfirmed
                case .refused("not_found"): .notFound
                case .refused, nil: .other
                }
        }
    }

    /// `nil` until the first list is here. A failed load keeps the last list.
    private(set) var list: ComputerTaskList?
    private(set) var isListOld = false
    /// The task that the person must confirm to stop.
    private(set) var toConfirm: ComputerTask?
    private(set) var stopping: Set<String> = []
    private(set) var stopFailures: [String: StopFailure] = [:]
    private var failedTask: ComputerTask?

    /// The task of the last failed stop, when the computer no longer lists it. It has no row for the reason.
    var unlistedTask: ComputerTask? {
        guard let failedTask, stopFailures[failedTask.id] != nil, listed(failedTask.id) == nil else { return nil }
        return failedTask
    }

    /// The count on the panel button.
    var runningCount: Int { list?.tasks.count { $0.state == .running } ?? 0 }

    @ObservationIgnored private let computer: any ComputerTasksControlling
    /// Only the answer to the newest request counts.
    @ObservationIgnored private var request = 0

    init(computer: any ComputerTasksControlling) {
        self.computer = computer
    }

    /// Reads the list. Call it again when the chat starts or ends a task.
    func load() async {
        request += 1
        let request = request
        do {
            let list = try await computer.list()
            guard request == self.request else { return }
            self.list = list
            isListOld = false
        } catch {
            guard request == self.request else { return }
            isListOld = true
            return
        }
        if let id = toConfirm?.id, !canStop(id) { toConfirm = nil }
        // The row of an ended task shows its end. In each other case the person must still see the reason.
        stopFailures = stopFailures.filter { listed($0.key).map { $0.state == .running } ?? true }
    }

    /// Shows the confirmation. It stops nothing.
    func askToStop(_ task: ComputerTask) {
        stopFailures = stopFailures.filter { listed($0.key) != nil }
        if canStop(task.id) { toConfirm = task }
    }

    func keepRunning() {
        toConfirm = nil
    }

    /// Stops one task. Call it only from the confirmation of this task.
    func stop(_ task: ComputerTask) async {
        toConfirm = nil
        guard canStop(task.id) else { return }
        stopping.insert(task.id)
        stopFailures[task.id] = nil
        do {
            let state = try await computer.stop(task.id)
            if let index = list?.tasks.firstIndex(where: { $0.id == task.id }) {
                list?.tasks[index].state = state
                list?.tasks[index].canStop = false
            }
        } catch {
            stopFailures[task.id] = StopFailure(error)
            failedTask = task
        }
        stopping.remove(task.id)
        await load()
    }

    private func listed(_ id: String) -> ComputerTask? {
        list?.tasks.first { $0.id == id }
    }

    private func canStop(_ id: String) -> Bool {
        guard !stopping.contains(id), let task = listed(id) else { return false }
        return task.state == .running && task.canStop
    }
}
