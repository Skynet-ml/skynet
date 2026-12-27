import PhosphorSwift
import SkynetCore
import SkynetUI
import SwiftUI

/// The list of the transcript: the SwiftUI list that `Features/Measurement` measures (SKY-1703).
///
/// Only this file knows the kind of the list. When the measurement fails, a UIKit list takes its place here,
/// with the same `ChatFeedRow` in its cells.
struct ChatFeedList: View {
    let store: ChatStore

    private static let endID = "end"
    fileprivate static let insets = EdgeInsets(
        top: SpacingTokens.sm, leading: SpacingTokens.lg, bottom: SpacingTokens.sm, trailing: SpacingTokens.lg)

    var body: some View {
        ScrollViewReader { proxy in
            List {
                // The row settings must go to each row, so a `Group` is right here.
                Group {
                    if store.page.hasOlder { ChatOlderRow(store: store).padding(Self.insets) }
                    ForEach(store.earlier) { ChatPlacedRow(item: $0, isNewest: false, store: store) }
                    ChatTurnRows(store: store)
                    Color.clear
                        .frame(height: 1)
                        .accessibilityHidden(true)
                        .padding(Self.insets)
                        .id(Self.endID)
                }
                // Each row has its own padding, so that the place of its content is the place of the full row.
                .chatListRow(insets: EdgeInsets())
            }
            .listStyle(.plain)
            .environment(\.defaultMinListRowHeight, 0)
            .scrollContentBackground(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .onScrollGeometryChange(for: ChatEndTracker.Place.self) { geometry in
                ChatEndTracker.Place(
                    offset: geometry.visibleRect.minY, screen: geometry.visibleRect.height,
                    content: geometry.contentSize.height)
            } action: { _, place in
                if store.scrolled(to: place) { proxy.scrollTo(Self.endID, anchor: .bottom) }
            }
            .background {
                ChatChangeWatcher(store: store) {
                    if store.isAtEnd { proxy.scrollTo(Self.endID, anchor: .bottom) }
                }
            }
            .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { store.listFrame = $0 }
            .onChange(of: store.olderAnchor) { _, anchor in
                if let anchor { proxy.scrollTo(anchor.id, anchor: UnitPoint(x: 0.5, y: anchor.y)) }
            }
            .onAppear {
                if store.isAtEnd { proxy.scrollTo(Self.endID, anchor: .bottom) }
            }
            .overlay(alignment: .bottom) {
                if store.page.end.hasNewMessages {
                    SkynetButton(Localized.text("mobile.chat.new"), icon: .arrowDown) {
                        store.showEnd()
                        proxy.scrollTo(Self.endID, anchor: .bottom)
                    }
                    .padding(.bottom, SpacingTokens.sm)
                }
            }
        }
    }
}

/// Only this view reads the rows of the newest turn, so the other rows do not update while it streams.
private struct ChatTurnRows: View {
    let store: ChatStore

    var body: some View {
        ForEach(store.turn) { ChatPlacedRow(item: $0, isNewest: true, store: store) }
    }
}

/// A row that reports its place on the screen while it is one of the first rows.
private struct ChatPlacedRow: View {
    let item: ChatItem
    let isNewest: Bool
    let store: ChatStore

    var body: some View {
        let isPlaced = store.placedIDs.contains(item.id)
        ChatFeedRow(item: item, isNewest: isNewest, store: store)
            .padding(insets)
            .onGeometryChange(for: CGRect?.self) { isPlaced ? $0.frame(in: .global) : nil } action: {
                store.placed(item.id, at: $0)
            }
    }

    /// The blocks of one answer have the space of one text between them.
    private var insets: EdgeInsets {
        var insets = ChatFeedList.insets
        if item.isContinuation { insets.top = SpacingTokens.xs }
        return insets
    }
}

/// Outside the list, because a row that is not on the screen hears of no change.
private struct ChatChangeWatcher: View {
    let store: ChatStore
    let onChange: () -> Void

    var body: some View {
        Color.clear.onChange(of: store.changes) { onChange() }
    }
}

/// Loads the messages before the first row when the person scrolls to it.
private struct ChatOlderRow: View {
    let store: ChatStore

    var body: some View {
        // Not a `Group`: it would give `onAppear` to each branch, so each end of a load would start the next one.
        VStack(spacing: 0) {
            if store.page.isLoadingOlder {
                ProgressView()
                    .accessibilityLabel(Localized.text("mobile.common.loading"))
                    .frame(minHeight: TouchTarget.minimum)
            } else {
                SkynetButton(
                    Localized.text(store.page.olderFailure == nil ? "mobile.chat.older" : "mobile.common.retry"),
                    kind: .plain
                ) { load() }
            }
        }
        .frame(maxWidth: .infinity)
        .onAppear {
            // A new list shows its top for a moment, before it goes to its end.
            if !store.isAtEnd, store.page.olderFailure == nil { load() }
        }
    }

    private func load() { Task { await store.model.loadOlder() } }
}
