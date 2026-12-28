#if canImport(SwiftUI)
import SkynetUI
import SwiftUI

/// The panel with the subagents and background commands of a computer chat.
struct ComputerTasksPanel: View {
    let tasks: ComputerTasks

    var body: some View {
        Group {
            if case .locked(let reason) = tasks.listFailure {
                ComputerLockedView(reason: reason) { await tasks.load() }
            } else {
                list
            }
        }
        .navigationTitle("mobile.computer_tasks.title")
        .task { await tasks.load() }
        .confirmationDialog(
            "mobile.computer_tasks.confirm.title", isPresented: asksToStop, titleVisibility: .visible,
            presenting: tasks.toConfirm
        ) { task in
            Button("mobile.computer_tasks.stop", role: .destructive) { Task { await tasks.stop(task) } }
            Button("mobile.computer_tasks.confirm.keep", role: .cancel) { tasks.keepRunning() }
        } message: { task in
            ComputerTaskName(task: task)
        }
    }

    private var list: some View {
        List {
            if let failure = tasks.listFailure {
                VStack(alignment: .leading) {
                    Text(failure.text)
                    Button("mobile.computer_tasks.try_again") { Task { await tasks.load() } }
                        .buttonStyle(.borderless)
                        .frame(minHeight: 44)
                }
            }
            if tasks.isPaused {
                VStack(alignment: .leading) {
                    Text("mobile.computers.locked.text")
                    Button("mobile.computers.locked.unlock") { Task { await tasks.load() } }
                        .buttonStyle(.borderless)
                        .frame(minHeight: 44)
                }
            }
            ForEach(tasks.unlistedTasks) { task in
                VStack(alignment: .leading) {
                    ComputerTaskName(task: task).lineLimit(2)
                    if let failure = tasks.stopFailures[task.id] {
                        Text(failure.text).font(.footnote).foregroundStyle(.red)
                    }
                }
            }
            if let list = tasks.list {
                Section {
                    if list.tasks.isEmpty {
                        Text("mobile.computer_tasks.empty").foregroundStyle(.secondary)
                    }
                    ForEach(list.tasks) { task in
                        ComputerTaskRow(
                            task: task,
                            isStopping: tasks.stopping.contains(task.id),
                            failure: tasks.stopFailures[task.id],
                            stop: { tasks.askToStop(task) })
                    }
                } footer: {
                    if list.isCut { Text("mobile.computer_tasks.cut") }
                }
            } else if tasks.listFailure == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .refreshable { await tasks.load() }
    }

    private var asksToStop: Binding<Bool> {
        Binding(get: { tasks.toConfirm != nil }, set: { if !$0 { tasks.keepRunning() } })
    }
}

extension ComputerTask.Kind {
    fileprivate var label: LocalizedStringKey {
        switch self {
        case .subagent: "mobile.computer_tasks.kind.subagent"
        case .command: "mobile.computer_tasks.kind.command"
        }
    }
}

private struct ComputerTaskName: View {
    let task: ComputerTask

    var body: some View {
        if task.name.isEmpty {
            Text(task.kind.label)
        } else {
            Text(verbatim: ComputerText.name(task.name))
        }
    }
}

private struct ComputerTaskRow: View {
    let task: ComputerTask
    let isStopping: Bool
    let failure: ComputerTasks.StopFailure?
    let stop: () -> Void

    var body: some View {
        HStack {
            Image(systemName: task.kind == .subagent ? "person.2" : "terminal")
                .accessibilityLabel(Text(task.kind.label))
            VStack(alignment: .leading) {
                ComputerTaskName(task: task).lineLimit(2)
                HStack {
                    Text(state)
                    if let startedAt = task.startedAt {
                        if task.state == .running {
                            Text(startedAt, style: .relative).environment(\.locale, Localized.locale)
                        } else {
                            Text(verbatim: startedAt.formatted(.dateTime.hour().minute().locale(Localized.locale)))
                        }
                    }
                }
                .font(.footnote).foregroundStyle(.secondary)
                if !task.lastLine.isEmpty {
                    Text(verbatim: ComputerText.name(task.lastLine))
                        .font(.footnote.monospaced()).lineLimit(1).truncationMode(.tail)
                }
                if let failure { Text(failure.text).font(.footnote).foregroundStyle(.red) }
            }
            Spacer()
            if isStopping {
                ProgressView().accessibilityLabel(Text("mobile.computer_tasks.stopping"))
            } else if task.state == .running, task.canStop {
                Button("mobile.computer_tasks.stop", role: .destructive, action: stop)
                    .buttonStyle(.borderless)
                    .frame(minWidth: 44, minHeight: 44)
            }
        }
    }

    private var state: LocalizedStringKey {
        switch task.state {
        case .running: "mobile.computer_tasks.state.running"
        case .done: "mobile.computer_tasks.state.done"
        case .failed: "mobile.computer_tasks.state.failed"
        case .stopped: "mobile.computer_tasks.state.stopped"
        case .lost: "mobile.computer_tasks.state.lost"
        }
    }
}

extension ComputerTasks.ListFailure {
    fileprivate var text: LocalizedStringKey {
        switch self {
        case .offline: "mobile.computer_tasks.error.offline"
        case .locked: "mobile.computers.locked.text"
        case .other: "mobile.computer_tasks.error.list"
        }
    }
}

extension ComputerTasks.StopFailure {
    fileprivate var text: LocalizedStringKey {
        switch self {
        case .cannotStop: "mobile.computer_tasks.error.cannot_stop"
        case .notConfirmed, .notKnown: "mobile.computer_tasks.error.not_known"
        case .locked(.noPasscode): "mobile.computers.locked.no_passcode"
        case .locked(.cancelled): "mobile.computer_chat.notice.not_confirmed"
        case .notFound: "mobile.computer_tasks.error.not_found"
        case .other: "mobile.computer_tasks.error.other"
        }
    }
}
#endif
