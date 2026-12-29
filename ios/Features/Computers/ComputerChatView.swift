#if canImport(SwiftUI) && canImport(UIKit)
import SkynetCore
import SkynetUI
import SwiftUI

/// One chat on a computer. `transcript` shows the blocks and gets an action that reports the
/// answer with this id.
struct ComputerChatView<Transcript: Sendable, Blocks: View>: View {
    let model: ComputerChatModel<Transcript>
    let askConsent: () -> Void
    @ViewBuilder let transcript: (Transcript, @escaping (String) -> Void) -> Blocks

    @State private var cardsHeight: CGFloat = 0
    @State private var hasNoMail = false
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        GeometryReader { screen in
            VStack(spacing: 0) {
                ComputerConnectionNotice(model: model)
                if let mode = model.status?.mode { ComputerModeMark(mode: mode) }
                if let status = model.status { ComputerMissingParts(status: status) }
                blocks.frame(maxWidth: .infinity, maxHeight: .infinity)
                ComputerChatNotices(model: model)
                // The cards are above the keyboard. They scroll, so a long command cuts nothing.
                ScrollView {
                    cards.onGeometryChange(for: CGFloat.self) { $0.size.height } action: { cardsHeight = $0 }
                }
                .scrollBounceBehavior(.basedOnSize)
                .frame(height: min(cardsHeight, screen.size.height * 0.6))
                ComputerComposerView(model: model, askConsent: askConsent)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) {
                VStack {
                    Text(verbatim: ComputerText.name(model.title)).font(.headline).lineLimit(1)
                    Text(verbatim: ComputerText.name(model.computer.name)).font(.caption).foregroundStyle(.secondary)
                }
                .accessibilityElement(children: .combine)
            }
            ToolbarItem(placement: .primaryAction) { ComputerPanelButton(panels: model.panels) }
        }
        .task { model.open() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { model.enteredBackground() }
            if phase == .active { Task { await model.returnedToFront() } }
        }
        .alert("mobile.computer_chat.report", isPresented: $hasNoMail) {
        } message: {
            Text(Localized.text("mobile.computer_chat.report.no_mail", ComputerChatReport.address))
        }
    }

    @ViewBuilder private var blocks: some View {
        if let content = model.transcript {
            transcript(content, report)
        } else if model.connectionFailure == nil {
            ProgressView("mobile.computers.connecting")
        } else {
            Color.clear
        }
    }

    private var cards: some View {
        VStack(spacing: 12) {
            if let status = model.status {
                ForEach(model.panels.visible) { model.panels.entry($0)?.card }
                ForEach(status.approvals) { ComputerApprovalCard(model: model, approval: $0) }
                ForEach(status.questions) { ComputerQuestionCard(model: model, question: $0) }
                if status.isQueueHeld, !status.queue.isEmpty { ComputerHeldQueueRow(model: model) }
                ForEach(status.queue) { ComputerQueuedMessageRow(model: model, message: $0) }
            }
        }
        .padding(.horizontal)
    }

    private func report(_ answerID: String) {
        let mail = ComputerChatReport.mail(
            subject: Localized.text("mobile.computer_chat.report.subject"), computerID: model.computer.id,
            chatID: model.chatID, answerID: answerID)
        guard let mail else { return }
        openURL(mail) { isOpen in hasNoMail = !isOpen }
    }
}
#endif
