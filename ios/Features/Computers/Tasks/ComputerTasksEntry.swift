import SkynetCore
#if canImport(SwiftUI)
import SwiftUI
#endif

/// The tasks panel of a chat. Its count is the number of running tasks.
final class ComputerTasksEntry: ComputerPanelEntry {
    let tasks: ComputerTasks
    private let context: ComputerPanelContext

    init(context: ComputerPanelContext) {
        self.context = context
        tasks = ComputerTasks(computer: ComputerTasksLink(context: context))
    }

    var badge: Int { tasks.runningCount }

    /// The count needs the list also when the panel is closed. It never asks for Face ID.
    func contextChanged() {
        guard context.connection == .connected, context.unlock.isOpen(context.computer.id) else { return }
        Task { [tasks] in await tasks.load() }
    }

    #if canImport(SwiftUI)
    var view: AnyView { AnyView(ComputerTasksPanel(tasks: tasks)) }
    #endif
}

/// Opens the command key for each command. A list has the last line of a command, so it is project content.
@MainActor
private struct ComputerTasksLink: ComputerTasksControlling {
    let context: ComputerPanelContext

    func list() async throws -> ComputerTaskList {
        try await openKey()
        // SKY-1733: send `tasks.list` for this chat.
        throw ComputerTasksError.connectionLost
    }

    func stop(_ id: String) async throws -> ComputerTask.State {
        try await openKey()
        // SKY-1733: send `tasks.stop` for this chat.
        throw ComputerTasksError.connectionLost
    }

    private func openKey() async throws {
        guard context.connection == .connected else { throw ComputerTasksError.connectionLost }
        do {
            try await context.unlock.unlock(context.computer.id)
        } catch {
            throw ComputerTasksError.locked(error as? UnlockFailure ?? .cancelled)
        }
        // The limits can change while the person looks at the question.
        guard context.policy?.allowedGroups.contains(.tasks) == true else {
            throw ComputerTasksError.refused("not_allowed")
        }
    }
}
