import SkynetUI
import SwiftUI

/// The root of the Inbox tab.
struct InboxTab: View {
    let session: AppSession

    var body: some View {
        NavigationStack {
            InboxListView(model: session.inbox, openTarget: session.open)
                .navigationTitle(Localized.text("mobile.tab.inbox"))
        }
    }
}
