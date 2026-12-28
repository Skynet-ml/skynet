import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// One chat. It needs a navigation stack around it, for its title and back button.
///
/// `below` is the place under the transcript, for the composer.
struct ChatTranscriptScreen<Below: View>: View {
    @Bindable private var store: ChatStore
    private let below: Below

    init(store: ChatStore, @ViewBuilder below: () -> Below) {
        self.store = store
        self.below = below()
    }

    private var page: ChatModel.State { store.page }
    private var model: ChatModel { store.model }

    var body: some View {
        VStack(spacing: 0) {
            if page.staleTextKey != nil {
                ChatMessages(staleTextKey: page.staleTextKey, onRetry: { refresh() })
                    .padding(.horizontal, SpacingTokens.lg)
                    .padding(.vertical, SpacingTokens.sm)
            }
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            if page.connection == .reconnecting {
                SkynetText(
                    Localized.text("mobile.chat.reconnecting"), style: TypeTokens.caption, color: ColorTokens.text2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, SpacingTokens.lg)
                    .padding(.vertical, SpacingTokens.xs)
            }
            below
        }
        .background(ColorTokens.background.color)
        .navigationTitle(
            Text(verbatim: page.title.isEmpty ? Localized.text("mobile.chat.untitled") : page.title))
        .navigationBarTitleDisplayMode(.inline)
        .skynetSheet(
            store.detail?.title ?? "", isPresented: $store.showsDetail
        ) {
            ChatDetail(store: store)
        }
        .chatWhileOnScreen(start: { model.start() }, stop: { model.stop() })
        .onChatNetworkChange { model.networkChanged(isOnline: $0) }
    }

    @ViewBuilder private var content: some View {
        switch page.phase {
        case .loading:
            ProgressView().accessibilityLabel(Localized.text("mobile.common.loading"))
        case .notFound:
            SkynetEmptyState(icon: .magnifyingGlass, title: Localized.text("errors.not_found"))
        case .failed(let failure):
            SkynetEmptyState(
                icon: .warningCircle, title: Localized.text(failure.textKey),
                actionTitle: Localized.text("mobile.common.retry"), action: { refresh() })
        case .ready:
            if store.isEmpty {
                SkynetEmptyState(icon: .chatCircle, title: Localized.text("mobile.chat.none"))
            } else {
                ChatFeedList(store: store)
            }
        }
    }

    private func refresh() { Task { await model.refresh() } }
}

extension ChatTranscriptScreen where Below == EmptyView {
    /// The transcript alone, only to read.
    init(store: ChatStore) {
        self.init(store: store) { EmptyView() }
    }
}
