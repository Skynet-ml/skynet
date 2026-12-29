import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The person's cloud chats, and the computers. It needs a navigation stack around it, for its title and search field.
struct ChatListScreen: View {
    let store: ChatListStore
    let balance: BalanceModel
    let computers: ComputersModel
    let onOpen: (ChatSummary) -> Void
    let onOpenComputer: () -> Void
    @State private var isRenaming = false
    @State private var renamed: ChatSummary?
    @State private var newTitle = ""

    private var state: ChatListModel.State { store.state }
    private var model: ChatListModel { store.model }

    var body: some View {
        List {
            Section {
                messages
                content
            } header: {
                SkynetText(Localized.text("mobile.chat.cloud"), style: TypeTokens.label, color: ColorTokens.text2)
                    .accessibilityAddTraits(.isHeader)
            }
            // The search is about the cloud chats.
            if state.search.isEmpty { ComputersSection(model: computers, open: onOpenComputer) }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(ColorTokens.background.color)
        .navigationTitle(Text(verbatim: Localized.text("mobile.tab.chat")))
        .searchable(
            text: Binding(get: { state.search }, set: { model.setSearch($0) }),
            prompt: Text(verbatim: Localized.text("mobile.chat.search"))
        )
        .refreshable {
            async let balanceLoad: Void = balance.load()
            async let computersLoad: Void = computers.load()
            await model.refresh()
            _ = await (balanceLoad, computersLoad)
        }
        .modifier(ChatDeleteDialog(chat: state.deletePrompt, model: model))
        .alert(
            Text(verbatim: Localized.text("mobile.chat.rename.title")),
            isPresented: $isRenaming,
            presenting: renamed
        ) { chat in
            TextField(text: $newTitle) { Text(verbatim: Localized.text("mobile.chat.rename.title")) }
            Button {
                let title = newTitle
                Task { await model.rename(chat, to: title) }
            } label: {
                Text(verbatim: Localized.text("mobile.chat.rename.action"))
            }
            cancelButton
        }
        .closesForNewScreen($isRenaming)
        .chatWhileOnScreen(start: { model.start() }, stop: { model.stop() })
        .onChatNetworkChange { model.networkChanged(isOnline: $0) }
    }

    @ViewBuilder private var messages: some View {
        // An empty view still takes the height of a row. The row settings must go to each row, so a `Group` is right.
        Group {
            if balance.state == .empty { EmptyBalanceBanner(balance: balance) }
            if state.staleTextKey != nil || state.notice != nil {
                ChatMessages(
                    staleTextKey: state.staleTextKey,
                    noticeKey: state.notice?.textKey,
                    onRetry: { refresh() },
                    onCloseNotice: { model.dismissNotice() }
                )
            }
        }
        .listRowSeparator(.hidden)
        .listRowBackground(ColorTokens.background.color)
    }

    @ViewBuilder private var content: some View {
        switch state.content {
        case .loading:
            loading
        case .failed(let failure):
            message(
                .warningCircle, title: Localized.text(failure.textKey),
                actionTitle: Localized.text("mobile.common.retry"))
        case .empty:
            message(
                .chatCircle, title: Localized.text("mobile.chat.empty_title"),
                text: Localized.text("mobile.chat.empty_text"))
        case .noMatch:
            message(
                .magnifyingGlass, title: Localized.text("mobile.chat.no_match.title"),
                text: Localized.text("mobile.chat.no_match.body"))
        case .chats(let chats):
            ForEach(chats) { chat in row(chat) }
            if state.olderFailed {
                SkynetButton(Localized.text("mobile.common.retry"), kind: .plain) { model.loadMore() }
                    .frame(maxWidth: .infinity)
                    .listRowSeparator(.hidden)
                    .listRowBackground(ColorTokens.background.color)
            } else if !state.hasAllChats {
                // The id changes with each page, so the row appears again and asks for the next one.
                loading
                    .id(chats.count)
                    .onAppear { model.loadMore(automatic: true) }
            }
        }
    }

    private var loading: some View {
        ProgressView()
            .accessibilityLabel(Localized.text("mobile.common.loading"))
            .frame(maxWidth: .infinity, minHeight: TouchTarget.minimum)
            .listRowSeparator(.hidden)
            .listRowBackground(ColorTokens.background.color)
    }

    private var cancelButton: some View {
        Button(role: .cancel) {
        } label: {
            Text(verbatim: Localized.text("mobile.common.cancel"))
        }
    }

    private func message(_ icon: Ph, title: String, text: String? = nil, actionTitle: String? = nil) -> some View {
        SkynetEmptyState(icon: icon, title: title, message: text, actionTitle: actionTitle) { refresh() }
            .listRowSeparator(.hidden)
            .listRowBackground(ColorTokens.background.color)
    }

    private func row(_ chat: ChatSummary) -> some View {
        let title = chat.shownTitle
        let activity = chat.activity.textKey.map { Localized.text($0) }
        let time = chat.updatedAt?.formatted(
            Date.RelativeFormatStyle(presentation: .named, locale: Localized.locale))
        let pinned = chat.isPinned ? Localized.text("mobile.chat.pinned") : nil
        return SkynetListRow(
            title,
            detail: [activity, pinned, time].compactMap { $0 }.joined(separator: " · "),
            icon: chat.icon
        ) { onOpen(chat) }
            .accessibilityLabel([title, activity, pinned, time].compactMap { $0 }.joined(separator: ", "))
            .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                // No destructive role: it would take the row away before the person confirms.
                Button {
                    model.askToDelete(chat)
                } label: {
                    Text(verbatim: Localized.text("mobile.chat.delete.action"))
                }
                .tint(ColorTokens.destructive.color)
                Button {
                    newTitle = chat.title
                    renamed = chat
                    isRenaming = true
                } label: {
                    Text(verbatim: Localized.text("mobile.chat.rename.action"))
                }
                .tint(ColorTokens.info.color)
            }
            .disabled(state.busyChatIDs.contains(chat.id))
            .listRowBackground(ColorTokens.background.color)
            .listRowSeparatorTint(ColorTokens.border.color)
    }

    private func refresh() { Task { await model.refresh() } }
}

extension ChatSummary {
    var shownTitle: String { title.isEmpty ? Localized.text("mobile.chat.untitled") : title }

    fileprivate var icon: Ph {
        switch activity {
        case .working: .circleNotch
        case .waiting: .question
        case .idle: isPinned ? .pushPin : .chatCircle
        }
    }
}

private struct ChatDeleteDialog: ViewModifier {
    let chat: ChatSummary?
    let model: ChatListModel

    func body(content: Content) -> some View {
        let isShown = chat != nil
        let isPresented = Binding(get: { isShown }, set: { if !$0 { model.dismissPrompt() } })
        return content.confirmationDialog(
            Text(verbatim: Localized.text("mobile.chat.delete.title")),
            isPresented: isPresented,
            titleVisibility: .visible,
            presenting: chat
        ) { chat in
            Button(role: .destructive) {
                Task { await model.confirmDelete(chat) }
            } label: {
                Text(verbatim: Localized.text("mobile.chat.delete.action"))
            }
            Button(role: .cancel) {
            } label: {
                Text(verbatim: Localized.text("mobile.common.cancel"))
            }
        } message: { chat in
            Text(verbatim: "\(chat.shownTitle)\n\(Localized.text("mobile.chat.delete.body"))")
        }
        .closesForNewScreen(isPresented)
    }
}
