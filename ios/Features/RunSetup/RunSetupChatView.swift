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
                    .onChange(of: page.chat.page.conversationID, initial: true) { _, id in
                        if let id { flow.chatBegan(id) }
                    }
            } else {
                SetupLoading().frame(maxHeight: .infinity)
            }
            SkynetButton(Localized.setup("review.title")) { flow.openReview() }
                .accessibilityIdentifier("setup-review")
                .disabled(state.conversationID == nil)
                .padding(SpacingTokens.lg)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { if let id = state.conversationID { store.open(id) } }
    }
}
