import Accessibility
import SkynetCore
import SkynetUI
import SwiftUI

/// The goal step after the first message: the chat, and the way to the review below it.
struct RunSetupChatView: View {
    let store: RunSetupChatStore
    let state: RunSetupFlow.State
    let flow: RunSetupFlow
    let balance: BalanceModel

    var body: some View {
        VStack(spacing: 0) {
            if let page = store.page {
                ChatPageView(page: page, balance: balance)
                    // Another chat at the same place starts its own work.
                    .id(page)
                    .onChange(of: page.chat.page, initial: true) { follow(page) }
                    .onChange(of: page.chat.changes) { follow(page) }
            } else {
                SetupLoading().frame(maxHeight: .infinity)
            }
            VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                notes
                saving
                SkynetButton(Localized.setup("review.title")) { flow.openReview() }
                    .accessibilityIdentifier("setup-review")
                    .disabled(!state.canOpenReview)
            }
            .padding(SpacingTokens.lg)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { if let id = state.conversationID { store.open(id) } }
        .onChange(of: state.patches.status) { _, status in
            guard case .failed = status, let text = state.patches.text else { return }
            AccessibilityNotification.Announcement(Localized.setup(text)).post()
        }
    }

    private func follow(_ page: ChatPageStore) {
        if let id = page.chat.page.conversationID { flow.chatBegan(id) }
        flow.chatChanged(page.chat.model.state)
    }

    /// What the agent changed and the setup does not have.
    @ViewBuilder private var notes: some View {
        let patches = state.patches
        if !patches.unsaved.isEmpty || patches.otherDeviceWon {
            let parts = patches.unsaved.map { Localized.setup($0.text) }
            let lines = (parts.isEmpty ? [] : [Localized.setup("save.left_out")] + parts)
                + (patches.otherDeviceWon ? [Localized.setup("save.kept")] : [])
            SkynetBanner(lines.joined(separator: "\n"), kind: .warning, onClose: { flow.dismissPatchNotes() })
        }
    }

    @ViewBuilder private var saving: some View {
        if let text = state.patches.text {
            if case .failed(let problem) = state.patches.status {
                // The one part that stops each save from the phone.
                let part = problem == .onComputer ? [RunSetupDesktopPart.newSecret(name: nil).text] : []
                SkynetBanner(
                    ([text] + part + [problem.text]).map { Localized.setup($0) }.joined(separator: "\n"), kind: .warning,
                    actionTitle: Localized.text("mobile.common.retry")
                ) { flow.saveAgain() }
            } else {
                SkynetText(Localized.setup(text), style: TypeTokens.secondary, color: ColorTokens.text2)
            }
        }
    }
}
