import SkynetCore
import SkynetUI
import SwiftUI

/// The content of the Inbox tab, below its title.
struct InboxListView: View {
    let model: InboxModel
    /// Opens a chat or a run. It never gets `.inbox`.
    let openTarget: (PushTarget) -> Void
    @State private var asksToClear = false

    var body: some View {
        // One container for all states. A modifier on the states themselves can run again at each change of the state.
        VStack(spacing: 0) { content }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(ColorTokens.background.color)
            .refreshable { await model.refresh() }
            .task { await model.refresh() }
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
            .closesForNewScreen($asksToClear)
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
                    Task { await model.retry() }
                }
            }
        case .empty:
            page {
                SkynetEmptyState(
                    icon: .tray,
                    title: Localized.text("mobile.inbox.empty_title"),
                    message: Localized.text("mobile.inbox.empty_text")
                )
            }
        }
    }

    /// Scrolls, so that large text is not cut and a pull refreshes.
    private func page(@ViewBuilder _ content: () -> some View) -> some View {
        ScrollView {
            content()
                .frame(maxWidth: .infinity)
                .padding(SpacingTokens.lg)
        }
    }

    private var list: some View {
        List {
            Group {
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

    private var clearRow: some View {
        HStack {
            Spacer()
            if model.snapshot.clearing {
                LoadingView()
            } else {
                SkynetButton(Localized.text("mobile.inbox.clear"), icon: .trash, kind: .plain) { asksToClear = true }
                    .disabled(!model.snapshot.canClear)
            }
        }
    }

    /// Loads by itself when it comes on the screen. After a failure only the button loads again.
    private var moreRow: some View {
        // Not a `Group`: it would give `onAppear` to each branch, and so to each change between them.
        VStack(spacing: 0) {
            if model.snapshot.loadingMore {
                LoadingView()
            } else {
                SkynetButton(Localized.text("mobile.inbox.more"), kind: .plain) { model.loadMore() }
            }
        }
        .frame(maxWidth: .infinity)
        .onAppear { model.loadMore(automatic: true) }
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
