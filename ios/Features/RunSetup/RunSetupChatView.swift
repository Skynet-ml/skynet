import Accessibility
import SkynetCore
import SkynetUI
import SwiftUI

/// The goal step after the first message: the chat, and the way to the review below it.
struct RunSetupChatView: View {
    let store: RunSetupChatStore
    let state: RunSetupFlow.State
    let flow: RunSetupFlow
    let session: AppSession

    var body: some View {
        VStack(spacing: 0) {
            if let page = store.page {
                ChatPageView(page: page, session: session)
                    // Another chat at the same place starts its own work.
                    .id(page)
                    .onChange(of: page.chat.page, initial: true) { follow(page) }
                    .onChange(of: page.chat.changes) { follow(page) }
            } else {
                SetupLoading().frame(maxHeight: .infinity)
            }
            VStack(alignment: .leading, spacing: SpacingTokens.sm) {
                turn
                SkynetButton(Localized.setup("review.title")) { flow.openReview() }
                    .accessibilityIdentifier("setup-review")
                    .disabled(!state.canOpenReview)
            }
            .padding(SpacingTokens.lg)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { if let id = state.conversationID { store.open(id) } }
        .onChange(of: notes) { _, notes in
            if !notes.isEmpty { AccessibilityNotification.Announcement(notes).post() }
        }
    }

    private func follow(_ page: ChatPageStore) {
        if let id = page.chat.page.conversationID { flow.chatBegan(id) }
        flow.chatChanged(page.chat.model.state)
    }

    /// What the agent changed and the setup does not have.
    private var notes: String {
        (state.turn?.notes ?? []).map { Localized.setup($0) }.joined(separator: "\n")
    }

    @ViewBuilder private var turn: some View {
        if !notes.isEmpty { SkynetBanner(notes, kind: .warning) }
        if state.turn?.isWorking == true {
            SkynetText(Localized.setup("save.working"), style: TypeTokens.secondary, color: ColorTokens.text2)
        }
    }
}
