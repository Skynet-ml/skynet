#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SwiftUI

/// The draft and its buttons: send, or steer, queue and stop while a turn runs.
struct ComputerComposerView<Transcript: Sendable>: View {
    @Bindable var model: ComputerChatModel<Transcript>
    /// Asks the person to allow the use of AI.
    let askConsent: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let key = model.obstacle?.textKey {
                Label(LocalizedStringKey(key), systemImage: "lock")
                if model.obstacle == .noConsent {
                    Button("mobile.consent.allow", action: askConsent).accessibilityIdentifier("computer-allow-ai")
                }
                if model.isRunning { stopButton }
            } else {
                TextField("mobile.computer_chat.composer.placeholder", text: $model.draft, axis: .vertical)
                    .lineLimit(1...6)
                    .disabled(model.isWorking)
                if model.status?.waitingIDs.isEmpty == false {
                    Text("mobile.computer_chat.composer.request_waits").font(.footnote).foregroundStyle(.secondary)
                }
                if model.waitsForFiles {
                    Text("mobile.computer_chat.composer.files_not_ready").font(.footnote).foregroundStyle(.secondary)
                }
                buttons
            }
        }
        .padding()
        .background(.bar)
    }

    private var buttons: some View {
        HStack {
            Menu("mobile.computer_chat.composer.more", systemImage: "ellipsis.circle") {
                Button("mobile.computer_chat.composer.compact") { Task { await model.compact() } }
                    .disabled(model.obstacle != nil || model.isWorking)
            }
            .labelStyle(.iconOnly)
            Spacer()
            if model.isWorking { ProgressView() }
            if model.isRunning {
                stopButton
                Button("mobile.computer_chat.composer.queue") { Task { await model.sendDraft(.queue) } }
                    .buttonStyle(.bordered)
                    .disabled(!model.canSendDraft)
            }
            Button {
                Task { await model.sendDraft(model.isRunning ? .steer : .send) }
            } label: {
                if model.isRunning {
                    Text("mobile.computer_chat.composer.steer")
                } else {
                    Text("mobile.computer_chat.composer.send")
                }
            }
            .buttonStyle(.borderedProminent)
            .disabled(model.isRunning ? !model.canSteerDraft : !model.canSendDraft)
        }
    }

    private var stopButton: some View {
        Button("mobile.computer_chat.composer.stop", role: .destructive) { Task { await model.stop() } }
            .buttonStyle(.bordered)
            .disabled(!model.canStop || model.isStopping)
    }
}

/// The queue after a stop. The next message does not start before the person says so.
struct ComputerHeldQueueRow<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>

    var body: some View {
        HStack {
            Text("mobile.computer_chat.queue.held")
            Spacer()
            Button("mobile.computer_chat.queue.resume") { Task { await model.resumeQueue() } }
                .buttonStyle(.bordered)
                .disabled(model.obstacle != nil || model.isWorking)
        }
        .computerCard()
    }
}

/// A message that waits for the end of the turn.
struct ComputerQueuedMessageRow<Transcript: Sendable>: View {
    let model: ComputerChatModel<Transcript>
    let message: ComputerChatQueuedMessage

    var body: some View {
        HStack {
            VStack(alignment: .leading) {
                Text("mobile.computer_chat.queue.waiting").font(.footnote).foregroundStyle(.secondary)
                Text(verbatim: message.text)
                if !model.canTakeBack(message) {
                    Text("mobile.computer_chat.queue.has_files").font(.footnote).foregroundStyle(.secondary)
                }
            }
            Spacer()
            Button("mobile.computer_chat.queue.take_back") { Task { await model.takeBack(message) } }
                .disabled(!model.canStop || model.isWorking || !model.canTakeBack(message))
        }
        .computerCard()
    }
}
#endif
