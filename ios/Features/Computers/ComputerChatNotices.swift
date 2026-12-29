#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

/// Says why the content has no updates. The content stays below it.
struct ComputerConnectionNotice<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>

    var body: some View {
        if let textKey = model.connectionTextKey {
            HStack {
                Label(LocalizedStringKey(textKey), systemImage: "wifi.slash")
                Spacer()
                if model.connection != .stopped(.removed), model.connection != .stopped(.keyChanged) {
                    Button("mobile.computers.try_again") { Task { await model.retry() } }
                }
            }
            .padding()
            .background(.bar)
        }
    }
}

/// The mark of a chat that does not ask before each action.
struct ComputerModeMark: View {
    let mode: ComputerChatMode

    var body: some View {
        if let effect = mode.effectKey {
            Label {
                VStack(alignment: .leading) {
                    Text(LocalizedStringKey(mode.textKey)).bold()
                    Text(LocalizedStringKey(effect))
                }
            } icon: {
                Image(systemName: "exclamationmark.shield")
            }
            .font(.footnote)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal)
            .padding(.vertical, 8)
            .background(.orange.opacity(0.2))
            .accessibilityElement(children: .combine)
        }
    }
}

/// Says which parts of the chat the computer did not send.
struct ComputerMissingParts: View {
    let status: ComputerChatStatus

    var body: some View {
        if status.hasOlder || status.isCut {
            VStack(alignment: .leading) {
                if status.hasOlder { Text("mobile.computer_chat.missing.older") }
                if status.isCut { Text("mobile.computer_chat.missing.cut") }
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal)
            .padding(.vertical, 8)
        }
    }
}

/// The results that the person must know. Each one stays until the person closes it or acts again.
struct ComputerChatNotices<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>

    var body: some View {
        ForEach(model.unanswered) { entry in
            VStack(alignment: .leading) {
                Text("mobile.computer_chat.not_confirmed").bold()
                Text("mobile.computer_chat.not_confirmed.detail")
                Text(verbatim: entry.text).lineLimit(3).textSelection(.enabled).foregroundStyle(.secondary)
                HStack {
                    if entry.resends < UnansweredCommands.maxResends {
                        Button("mobile.composer.again.action") { Task { await model.sendAgain(entry) } }
                            .disabled(!model.canSendAgain(entry))
                    }
                    Spacer()
                    Button("mobile.computer_chat.not_confirmed.dismiss") { model.dismiss(entry) }
                }
                .frame(minHeight: 44)
            }
            .font(.footnote)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal)
        }
        if model.showsResultUnknown {
            row(Localized.text("mobile.computers.error.answer_lost")) { model.isResultUnknown = false }
        }
        if let notice = model.notice {
            row(text(notice)) { model.notice = nil }
        }
    }

    private func text(_ notice: ComputerChatNotice) -> String {
        if case .answered(let device) = notice {
            Localized.text(notice.textKey, ComputerText.name(device))
        } else {
            Localized.text(notice.textKey)
        }
    }

    private func row(_ text: String, close: @escaping () -> Void) -> some View {
        HStack {
            Text(verbatim: text)
            Spacer()
            Button(action: close) { Image(systemName: "xmark").frame(minWidth: 44, minHeight: 44) }
                .accessibilityLabel(Text("mobile.computers.close"))
        }
        .font(.footnote)
        .padding(.horizontal)
    }
}
#endif
