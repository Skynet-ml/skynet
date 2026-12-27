import SkynetUI
import SwiftUI

/// The root of the Inbox tab.
struct InboxTab: View {
    let session: AppSession

    var body: some View {
        NavigationStack {
            ScrollView {
                SkynetEmptyState(
                    icon: .tray,
                    title: Localized.text("mobile.inbox.empty_title"),
                    message: Localized.text("mobile.inbox.empty_text")
                )
                .padding(SpacingTokens.lg)
            }
            .background(ColorTokens.background.color)
            .navigationTitle(Localized.text("mobile.tab.inbox"))
        }
    }
}
