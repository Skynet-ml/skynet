import SkynetUI
import SwiftUI

/// The four tabs. Each root is a file in its feature folder.
struct TabsView: View {
    @Bindable var session: AppSession
    let signOut: @MainActor () async -> Bool

    var body: some View {
        TabView(selection: $session.tab) {
            Tab(value: AppSession.Tab.runs) {
                RunsTab(session: session)
            } label: {
                Label(Localized.text("mobile.tab.runs"), systemImage: "chart.line.uptrend.xyaxis")
            }
            Tab(value: AppSession.Tab.chat) {
                ChatTab(session: session)
            } label: {
                Label(Localized.text("mobile.tab.chat"), systemImage: "bubble.left")
            }
            Tab(value: AppSession.Tab.inbox) {
                InboxTab(session: session)
            } label: {
                Label(Localized.text("mobile.tab.inbox"), systemImage: "tray")
            }
            .badge(session.inbox.snapshot.unread ?? 0)
            Tab(value: AppSession.Tab.account) {
                AccountTab(session: session, signOut: signOut)
            } label: {
                Label(Localized.text("mobile.nav.account"), systemImage: "person.crop.circle")
            }
        }
        .tint(ColorTokens.primary.color)
        .task { await session.balance.load() }
    }
}

/// Says that the balance is empty. It is a fact and not an error, and it names no way to pay.
struct EmptyBalanceBanner: View {
    let balance: BalanceModel

    var body: some View {
        if balance.state == .empty { SkynetBanner(Localized.text("mobile.balance.empty_notice")) }
    }
}
