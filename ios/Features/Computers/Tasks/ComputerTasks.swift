import Foundation
import Observation

/// The subagents and background commands of a computer chat.
@MainActor
@Observable
final class ComputerTasks {
    enum ListFailure: Equatable {
        case offline
        case locked(UnlockFailure)
        case other
    }

    enum StopFailure: Equatable {
        case cannotStop
        case notConfirmed
        case notFound
        /// The answer got lost, so the task may still run.
        case notKnown
        case locked(UnlockFailure)
        case other

        fileprivate init(_ error: any Error) {
            self =
                switch error as? ComputerTasksError {
                case .connectionLost: .notKnown
                case .locked(let reason): .locked(reason)
                case .refused("cannot_stop"): .cannotStop
                case .refused("not_confirmed"): .notConfirmed
                case .refused("not_found"): .notFound
                case .refused, .keyClosed, nil: .other
                }
        }
    }

    /// `nil` until the first list is here, after a refusal, and while the key is closed. Offline keeps the last list.
    private(set) var list: ComputerTaskList?
    private(set) var listFailure: ListFailure?
    /// A read found the key closed, so the list can be old. The panel says so.
    private(set) var isPaused = false
    /// The task that the person must confirm to stop.
    private(set) var toConfirm: ComputerTask?
    private(set) var stopping: Set<String> = []
    private(set) var stopFailures: [String: StopFailure] = [:]
    private var failedTasks: [String: ComputerTask] = [:]

    /// The tasks whose stop failed and that the computer no longer lists. They have no row for the reason.
    var unlistedTasks: [ComputerTask] {
        failedTasks.values
            .filter { stopFailures[$0.id] != nil && listed($0.id) == nil }
            .sorted { $0.id < $1.id }
    }

    /// The count on the panel button.
    var runningCount: Int { list?.tasks.count { $0.state == .running } ?? 0 }

    @ObservationIgnored private let computer: any ComputerTasksControlling
    /// The numbers of the last request and of the last answer that counts. A chat can change faster than the
    /// computer answers, so each answer shows until a newer one is here.
    @ObservationIgnored private var request = 0
    @ObservationIgnored private var answer = 0
    /// The last request that found the key closed.
    @ObservationIgnored private var closedRequest = 0
    /// The confirmed ends. A list can still say for a moment that such a task runs.
    @ObservationIgnored private var ends: [String: ComputerTask.State] = [:]

    init(computer: any ComputerTasksControlling) {
        self.computer = computer
    }

    /// Reads the list. Call it again when the chat starts or ends a task.
    /// A load that the person did not start has `asks: false`, and it never asks for Face ID.
    func load(asks: Bool = true) async {
        request += 1
        let request = request
        do {
            let list = try await computer.list(asks: asks)
            guard request > answer else { return }
            answer = request
            self.list = list
            isPaused = false
            showEnds()
            listFailure = nil
        } catch ComputerTasksError.keyClosed {
            closedRequest = max(closedRequest, request)
            if request > answer, list != nil {
                isPaused = true
                listFailure = nil
            }
            return
        } catch {
            guard request > answer else { return }
            answer = request
            switch error as? ComputerTasksError {
            case .connectionLost:
                listFailure = .offline
                return
            case .locked(let reason): listFailure = .locked(reason)
            case .refused, .keyClosed, nil: listFailure = .other
            }
            list = nil
            isPaused = false
            toConfirm = nil
            return
        }
        if let id = toConfirm?.id, !canStop(id) { toConfirm = nil }
        // The row of an ended task shows its end. In each other case the person must still see the reason.
        stopFailures = stopFailures.filter { listed($0.key).map { $0.state == .running } ?? true }
        // This answer can be older than the change that a later request could not read.
        if closedRequest > request { await load(asks: false) }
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
            ends[task.id] = try await computer.stop(task.id)
            showEnds()
        } catch {
            stopFailures[task.id] = StopFailure(error)
            failedTasks[task.id] = task
            if case ComputerTasksError.locked = error {
                // Nothing went out, and a new list would ask the person again.
                stopping.remove(task.id)
                return
            }
        }
        stopping.remove(task.id)
        // The key can close during the stop, and the person did not ask for this list.
        await load(asks: false)
    }

    private func showEnds() {
        for (index, task) in (list?.tasks ?? []).enumerated() where task.state == .running {
            guard let end = ends[task.id], end != .running else { continue }
            list?.tasks[index].state = end
            list?.tasks[index].canStop = false
        }
    }

    private func listed(_ id: String) -> ComputerTask? {
        list?.tasks.first { $0.id == id }
    }

    private func canStop(_ id: String) -> Bool {
        guard !stopping.contains(id), let task = listed(id) else { return false }
        return task.state == .running && task.canStop
    }
}
