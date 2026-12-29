import Foundation
import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The tasks panel of a chat. Its count is the number of running tasks.
final class ComputerTasksEntry: ComputerPanelEntry {
    let tasks: ComputerTasks
    private let context: ComputerPanelContext
    private lazy var work = ComputerWorkReader { [weak self] in await self?.load() }

    convenience init(context: ComputerPanelContext) {
        self.init(context: context, interval: .seconds(15))
    }

    /// The computer sends no event for a task that ends after its turn, so a running task is read again
    /// after each interval.
    init(context: ComputerPanelContext, interval: Duration) {
        self.context = context
        tasks = ComputerTasks(computer: ComputerTasksLink(context: context))
        Task { [weak self] in
            while self != nil {
                try? await Task.sleep(for: interval)
                if let self, self.badge > 0 { self.workChanged() }
            }
        }
    }

    var badge: Int { tasks.runningCount }

    /// The count needs the list also when the panel is closed. It never asks for Face ID.
    func contextChanged() {
        Task { await load() }
    }

    func workChanged() { work.readAgain() }

    private func load() async {
        guard context.connection == .connected else { return }
        await tasks.load(asks: false)
    }

    #if canImport(SwiftUI)
    var view: AnyView { AnyView(ComputerTasksPanel(tasks: tasks)) }
    #endif
}

/// Opens the command key for each command. A list has the last line of a command, so it is project content.
@MainActor
private struct ComputerTasksLink: ComputerTasksControlling {
    let context: ComputerPanelContext

    func list(asks: Bool) async throws -> ComputerTaskList {
        try await openKey(asks: asks)
        let answer: ListAnswer = try await send(.tasksList, asks: asks)
        return ComputerTaskList(tasks: answer.tasks.map(\.task), isCut: answer.truncated ?? false)
    }

    func stop(_ id: String) async throws -> ComputerTask.State {
        try await openKey(asks: true)
        let answer: StopAnswer = try await send(.tasksStop, body: ["task_id": id], asks: true)
        return answer.state
    }

    private func send<Answer: Decodable>(
        _ type: RemoteCommandType, body: [String: String] = [:], asks: Bool
    ) async throws -> Answer {
        do {
            let command = try RemoteCommand(type, chatID: context.chatID, body: body)
            let data = try await context.relay.send(command, timeout: .seconds(30))
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            return try decoder.decode(Answer.self, from: data)
        } catch RelayFailure.refused(let code, let reason) {
            throw ComputerTasksError.refused(reason.isEmpty ? code : reason)
        } catch RelayFailure.locked {
            throw asks ? ComputerTasksError.locked(.cancelled) : .keyClosed
        } catch {
            // After a stop, an answer that the phone cannot read is also an unknown end.
            throw ComputerTasksError.connectionLost
        }
    }

    private func openKey(asks: Bool) async throws {
        guard context.connection == .connected else { throw ComputerTasksError.connectionLost }
        guard asks || context.unlock.isOpen(context.computer.id) else { throw ComputerTasksError.keyClosed }
        do {
            if asks { try await context.unlock.unlock(context.computer.id) }
        } catch {
            throw ComputerTasksError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        guard context.policy?.allowedGroups.contains(.tasks) == true else {
            throw ComputerTasksError.refused("not_allowed")
        }
    }
}

private struct ListAnswer: Decodable {
    let tasks: [TaskRow]
    let truncated: Bool?
}

private struct StopAnswer: Decodable {
    let state: ComputerTask.State
}

private struct TaskRow: Decodable {
    let taskId: String
    let kind: String
    let title: String
    let state: ComputerTask.State
    let stoppable: Bool
    let startedAt: Double?
    let lastLine: String?

    var task: ComputerTask {
        ComputerTask(
            id: taskId, kind: kind == "subagent" ? .subagent : .command, name: title, state: state,
            startedAt: startedAt.map { Date(timeIntervalSince1970: $0 / 1000) }, lastLine: lastLine ?? "",
            canStop: stoppable)
    }
}
