#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

/// The way to the terminals in the chat list of a computer. It is there only while the computer allows them.
struct ComputerTerminalRow: View {
    let terminals: ComputerTerminals

    var body: some View {
        if terminals.isAllowed {
            NavigationLink {
                ComputerTerminalPanel(terminals: terminals)
            } label: {
                Label("mobile.computer_chat.panel.terminal", systemImage: "terminal")
            }
        }
    }
}

/// The list of terminals on one computer. The panel of a chat and the row of a computer show it.
struct ComputerTerminalPanel: View {
    let terminals: ComputerTerminals

    var body: some View {
        Group {
            if terminals.isAllowed, let reason = terminals.lockReason {
                ComputerLockedView(reason: reason) { await terminals.load() }
            } else {
                list
            }
        }
        .navigationTitle("mobile.computer_chat.panel.terminal")
        .task(id: terminals.isAllowed) { await terminals.load() }
        .refreshable { await terminals.load() }
        .fullScreenCover(item: Binding(get: { terminals.current }, set: { _ in })) { terminal in
            ComputerTerminalView(terminals: terminals, terminal: terminal)
        }
    }

    private var list: some View {
        List {
            if terminals.isAllowed {
                Section {
                    Text(Localized.text("mobile.computer_terminal.warning", ComputerText.name(terminals.computerName)))
                }
                if let problem = terminals.problem {
                    Section {
                        Text(LocalizedStringKey(problem.textKey))
                        Button("mobile.computers.try_again") { Task { await terminals.load() } }
                    }
                }
                running
                folders
            } else {
                Text("mobile.computer_terminal.problem.not_allowed")
            }
        }
    }

    @ViewBuilder private var running: some View {
        if let running = terminals.running, !running.isEmpty {
            Section("mobile.computer_terminal.running") {
                ForEach(running) { terminal in
                    Button { Task { await terminals.resume(terminal) } } label: {
                        Text(verbatim: ComputerText.name(terminal.folderName))
                    }
                }
            }
        }
    }

    private var folders: some View {
        Section {
            ForEach(terminals.folders) { folder in
                Button { Task { await terminals.start(in: folder) } } label: {
                    Text(verbatim: ComputerText.name(folder.name))
                }
                .disabled(!terminals.canStart)
            }
        } header: {
            Text("mobile.computer_terminal.new")
        } footer: {
            if terminals.folders.isEmpty {
                Text("mobile.computer_terminal.no_folders")
            } else if (terminals.running?.count ?? 0) >= ComputerTerminals.limit {
                Text("mobile.computer_terminal.problem.too_many")
            }
        }
    }
}
#endif
