import SkynetUI
import SwiftUI

/// The root of the Runs tab.
struct RunsTab: View {
    let session: AppSession

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: SpacingTokens.lg) {
                    EmptyBalanceBanner(balance: session.balance)
                    SkynetEmptyState(
                        icon: .chartLine,
                        title: Localized.text("mobile.runs.empty_title"),
                        message: Localized.text("mobile.runs.empty_text")
                    )
                }
                .padding(SpacingTokens.lg)
            }
            .background(ColorTokens.background.color)
            .navigationTitle(Localized.text("mobile.tab.runs"))
            .refreshable { await session.balance.load() }
        }
    }
}
