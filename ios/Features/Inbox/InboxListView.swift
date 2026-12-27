import SkynetCore
import SkynetUI
import SwiftUI

/// The content of the Inbox tab, below its title.
struct InboxListView: View {
    let model: InboxModel
    let isOffline: Bool
    /// Opens a chat or a run. It never gets `.inbox`.
    let openTarget: (PushTarget) -> Void
    @State private var asksToClear = false

    var body: some View {
        content
            .background(ColorTokens.background.color)
            .refreshable { await model.refresh() }
            .task { await model.refresh() }
            .onChange(of: isOffline) { _, isOffline in
                if !isOffline { Task { await model.refresh() } }
            }
            .confirmationDialog(
                Text(verbatim: Localized.text("mobile.inbox.clear")),
                isPresented: $asksToClear,
                titleVisibility: .visible
            ) {
                Button(role: .destructive) {
                    Task { await model.clear() }
                } label: {
                    Text(verbatim: Localized.text("mobile.inbox.clear"))
                }
                Button(role: .cancel) {
                } label: {
                    Text(verbatim: Localized.text("mobile.common.cancel"))
                }
            } message: {
                Text(verbatim: Localized.text("mobile.inbox.clear_confirm"))
            }
    }

    @ViewBuilder private var content: some View {
        switch model.snapshot.content {
        case .items:
            list
        case .loading:
            page { LoadingView() }
        case .failed:
            page {
                SkynetEmptyState(
                    icon: .warningCircle,
                    title: Localized.text("mobile.inbox.load_error"),
                    actionTitle: Localized.text("mobile.common.retry")
                ) {
                    Task { await model.refresh() }
                }
            }
        case .empty:
            page {
                SkynetEmptyState(
                    icon: .tray,
                    title: Localized.text("mobile.inbox.empty_title"),
                    message: Localized.text("mobile.inbox.empty")
                )
            }
        }
    }

    /// Scrolls, so that large text is not cut and a pull refreshes.
    private func page(@ViewBuilder _ content: () -> some View) -> some View {
        ScrollView {
            VStack(spacing: SpacingTokens.lg) {
                offlineBanner
                content()
            }
            .padding(SpacingTokens.lg)
        }
    }

    private var list: some View {
        List {
            Group {
                offlineBanner
                if model.clearFailed {
                    SkynetBanner(
                        Localized.text("mobile.inbox.clear_error"),
                        kind: .error,
                        onClose: { model.closeClearError() }
                    )
                }
                clearRow
                ForEach(model.snapshot.items) { item in
                    InboxRowView(item: item) { open(item) }
                }
                if model.snapshot.hasMore { moreRow }
            }
            .listRowBackground(ColorTokens.background.color)
            .listRowSeparatorTint(ColorTokens.borderSubtle.color)
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
    }

    @ViewBuilder private var offlineBanner: some View {
        if isOffline { SkynetBanner(Localized.text("errors.network"), kind: .warning) }
    }

    private var clearRow: some View {
        HStack {
            Spacer()
            if model.snapshot.clearing {
                LoadingView()
            } else {
                SkynetButton(Localized.text("mobile.inbox.clear"), icon: .trash, kind: .plain) { asksToClear = true }
                    .disabled(!model.snapshot.canClear(isOffline: isOffline))
            }
        }
    }

    /// Loads by itself when it comes on the screen. The button stays for a retry after a failure.
    @ViewBuilder private var moreRow: some View {
        Group {
            if model.snapshot.loadingMore {
                LoadingView()
            } else {
                SkynetButton(Localized.text("mobile.inbox.more"), kind: .plain) { model.loadMore() }
            }
        }
        .frame(maxWidth: .infinity)
        .onAppear { model.loadMore() }
    }

    private func open(_ item: NotificationItem) {
        let target = model.open(item)
        if target != .inbox { openTarget(target) }
    }
}

private struct LoadingView: View {
    var body: some View {
        ProgressView()
            .frame(minWidth: TouchTarget.minimum, minHeight: TouchTarget.minimum)
            .accessibilityLabel(Text(verbatim: Localized.text("mobile.common.loading")))
    }
}
