import SkynetCore
import SkynetUI
import SwiftUI

/// The root of the Runs tab.
struct RunsTab: View {
    let session: AppSession

    var body: some View {
        // The account's id is new with each sign-in, so no store, page or row lives on into the next one.
        RunsRoot(session: session).id(session.account)
    }
}

private struct RunsRoot: View {
    private let session: AppSession
    private let connection: SignedInRunsConnection
    @State private var list: RunListStore
    @State private var path: [RunRoute] = []
    @State private var setup: RunSetupEntry?
    /// The chat of a start with an open result, also from an earlier launch of the app.
    @State private var openStart: String?

    // It has no account: each call brings its own token.
    private static let streams = URLSessionEventStreamConnection()

    init(session: AppSession) {
        let connection = SignedInRunsConnection(
            client: session.client, streams: Self.streams, baseURL: AppConfiguration.current.apiBaseURL)
        self.session = session
        self.connection = connection
        _list = State(initialValue: RunListStore(
            RunListModel(connection: connection, me: session.account.email)))
    }

    var body: some View {
        NavigationStack(path: $path) {
            RunListScreen(store: list, balance: session.balance) { path = [RunRoute(id: $0.id)] }
                .safeAreaInset(edge: .top, spacing: 0) {
                    if let openStart {
                        OpenStartBanner { setup = RunSetupEntry(conversationID: openStart) }
                    }
                }
                .toolbar {
                    ToolbarItem(placement: .primaryAction) {
                        Button { setup = RunSetupEntry(conversationID: nil) } label: {
                            Label(Localized.setup("new_run"), systemImage: "plus")
                        }
                        .accessibilityIdentifier("new-run")
                    }
                }
                .navigationDestination(for: RunRoute.self) { route in
                    RunPage(runID: route.id, connection: connection, session: session) {
                        setup = RunSetupEntry(conversationID: $0)
                    }
                        // Another run at the same place gets its own store.
                        .id(route)
                }
        }
        .onAppear { findOpenStart() }
        .fullScreenCover(item: $setup, onDismiss: { findOpenStart() }) { entry in
            RunSetupCover(session: session, conversationID: entry.conversationID) { setup = nil }
        }
        .onChange(of: RunOpener.shared.request, initial: true) {
            guard let id = RunOpener.shared.take(for: session.account) else { return }
            path = [RunRoute(id: id)]
        }
    }

    private func findOpenStart() {
        openStart = RunSetupStore(account: session.account.email).pendingStarts.keys.min()
    }
}

private struct RunRoute: Hashable {
    let id: String
}

/// Keeps the stores of one opened run for as long as its page is open.
private struct RunPage: View {
    @State private var store: RunDetailStore
    @State private var repeatStore: RunRepeatStore
    private let onCopied: (String) -> Void

    init(
        runID: String, connection: SignedInRunsConnection, session: AppSession, onCopied: @escaping (String) -> Void
    ) {
        _store = State(initialValue: RunDetailStore(
            RunDetailModel(runID: runID, connection: connection, me: session.account.email)))
        _repeatStore = State(initialValue: RunRepeatStore(
            RunRepeatModel(runID: runID, connection: session.setupConnection)))
        self.onCopied = onCopied
    }

    var body: some View { RunDetailScreen(store: store, repeatStore: repeatStore, onCopied: onCopied) }
}
