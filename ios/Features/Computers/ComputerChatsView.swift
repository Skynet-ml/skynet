#if canImport(SwiftUI)
import SkynetCore
import SkynetUI
import SwiftUI

/// The chats of one computer. The title is always the name of the computer.
struct ComputerChatsView<Destination: View>: View {
    let model: ComputerChatsModel
    /// The terminals of this computer. Nothing while nobody gives this list the limits of the computer.
    var terminals: ComputerTerminals?
    let pairAgain: () -> Void
    @ViewBuilder let destination: (ComputerChat) -> Destination

    var body: some View {
        Group {
            switch model.access {
            case .open: list
            case .locked: ComputerLockedView(reason: .cancelled) { await model.open() }
            case .noPasscode: ComputerLockedView(reason: .noPasscode) { await model.open() }
            }
        }
        .navigationTitle(Text(verbatim: model.computer.name))
        .task { await model.open() }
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
            if let terminals { ComputerTerminalRow(terminals: terminals) }
            if let chats = model.chats {
                ForEach(chats) { chat in
                    NavigationLink {
                        destination(chat)
                    } label: {
                        ComputerChatRow(chat: chat)
                    }
                }
                if chats.isEmpty { Text("mobile.computers.chats.empty") }
            }
        }
    }
}

struct ComputerChatRow: View {
    let chat: ComputerChat

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: chat.title)
            Label(Localized.text(chat.mark.textKey), systemImage: symbol)
                .font(.subheadline)
                .foregroundStyle(chat.mark == .needsYou ? Color.orange : Color.secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private var symbol: String {
        switch chat.mark {
        case .working: "circle.dotted"
        case .needsYou: "hand.raised"
        case .done: "checkmark.circle"
        case .failed: "exclamationmark.triangle"
        }
    }
}
#endif
