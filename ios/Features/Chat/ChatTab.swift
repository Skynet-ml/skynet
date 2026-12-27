import SkynetUI
import SwiftUI

/// The root of the Chat tab: the chats in the cloud, and the computers of the person.
struct ChatTab: View {
    let session: AppSession

    var body: some View {
        NavigationStack {
            List {
                Section {
                    EmptyBalanceBanner(balance: session.balance)
                    SkynetEmptyState(
                        icon: .chatCircle,
                        title: Localized.text("mobile.chat.empty_title"),
                        message: Localized.text("mobile.chat.empty_text")
                    )
                } header: {
                    SkynetText(Localized.text("mobile.chat.cloud"), style: TypeTokens.label, color: ColorTokens.text2)
                        .accessibilityAddTraits(.isHeader)
                }
                .listRowSeparator(.hidden)
                .listRowBackground(Color.clear)
                // No build defines it. The remote control issues put their section here and remove the condition.
                #if REMOTE_CONTROL
                Section {}
                #endif
            }
            .listStyle(.plain)
            .scrollContentBackground(.hidden)
            .background(ColorTokens.background.color)
            .navigationTitle(Localized.text("mobile.tab.chat"))
            .refreshable { await session.balance.load() }
        }
    }
}
