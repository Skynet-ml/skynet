#if canImport(SwiftUI)
import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The chats of one computer. The title is always the name of the computer.
struct ComputerChatsView: View {
    let model: ComputerChatsModel
    let pairAgain: () -> Void
    let newChat: () -> Void

    var body: some View {
        Group {
            switch model.access {
            case .open: list
            case .locked: ComputerLockedView(reason: .cancelled) { await model.open() }
            case .noPasscode: ComputerLockedView(reason: .noPasscode) { await model.open() }
            }
        }
        .navigationTitle(Text(verbatim: model.computer.name))
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                SkynetButton(icon: .notePencil, label: Localized.text("mobile.chat.untitled"), action: newChat)
                    .disabled(model.access != .open || model.needsPairing)
                    .accessibilityIdentifier("new-computer-chat")
            }
        }
        // The "New chat" sheet can replace the model of this page.
        .task(id: ObjectIdentifier(model)) { await model.open() }
    }

    private var list: some View {
        List {
            if let failure = model.failure {
                Section {
                    Text(Localized.text(failure.textKey))
                    if model.needsPairing {
                        Button("mobile.computers.pair_again", action: pairAgain)
                    } else {
                        Button("mobile.computers.try_again") { Task { await model.retry() } }
                    }
                }
            } else if model.chats == nil {
                ProgressView("mobile.computers.connecting")
            }
            if let terminals = model.terminals { ComputerTerminalRow(terminals: terminals) }
            if let chats = model.chats {
                ForEach(chats) { chat in
                    NavigationLink(value: ChatTabPage.computerChat(chat)) { ComputerChatRow(chat: chat) }
                        .accessibilityIdentifier("computer-chat")
                }
                if chats.isEmpty { Text("mobile.computers.chats.empty") }
            }
            if let routes = model.routes { ComputerConnectionSection(model: routes) }
        }
    }
}

struct ComputerChatRow: View {
    let chat: ComputerChat

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: chat.title)
            if let mark = chat.mark {
                Label(Localized.text(mark.textKey), systemImage: symbol(mark))
                    .font(.subheadline)
                    .foregroundStyle(mark == .needsYou ? Color.orange : Color.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private func symbol(_ mark: ComputerChat.Mark) -> String {
        switch mark {
        case .working: "circle.dotted"
        case .needsYou: "hand.raised"
        case .done: "checkmark.circle"
        case .failed: "exclamationmark.triangle"
        }
    }
}
#endif
