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
    @State private var consent: AIConsentPrompt
    @State private var path: [RunRoute] = []
    @State private var setup: RunSetupEntry?
    @State private var starts: RunSetupStartsStore
    /// Keeps the chats of a setup, also when the Chat tab was never open.
    @State private var chats: ChatPages

    // It has no account: each call brings its own token.
    private static let streams = URLSessionEventStreamConnection()

    init(session: AppSession) {
        let connection = SignedInRunsConnection(
            client: session.client, streams: Self.streams, baseURL: AppConfiguration.current.apiBaseURL)
        self.session = session
        self.connection = connection
        let consent = AIConsentPrompt(model: session.consent)
        _consent = State(initialValue: consent)
        _list = State(initialValue: RunListStore(
            RunListModel(connection: connection, me: session.account.email), consent: consent))
        _starts = State(initialValue: RunSetupStartsStore(
            RunSetupStarts(store: RunSetupStore(account: session.account.email))))
        _chats = State(initialValue: ChatPages.of(session))
    }

    var body: some View {
        NavigationStack(path: $path) {
            RunListScreen(store: list, balance: session.balance) { path = [RunRoute(id: $0.id)] }
                .safeAreaInset(edge: .top, spacing: 0) {
                    // The setup screen shows its own start. This list stays in the hierarchy behind that screen, and
                    // VoiceOver would read each change of the start two times.
                    if setup == nil, let start = starts.shown {
                        RunStartBanner(
                            start: start,
                            onOpenSetup: {
                                setup = RunSetupEntry(
                                    conversationID: start.conversationID, opensChat: start.status == .unfinished)
                            },
                            onOpenRun: { id in
                                starts.model.dismiss()
                                path = [RunRoute(id: id)]
                            },
                            onDismiss: { starts.model.dismiss() })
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
                .aiConsentSheet(consent)
                .navigationDestination(for: RunRoute.self) { route in
                    RunPage(runID: route.id, connection: connection, session: session) {
                        starts.model.copied(into: $0)
                        setup = RunSetupEntry(conversationID: $0)
                    }
                        // Another run at the same place gets its own store.
                        .id(route)
                }
        }
        .fullScreenCover(item: $setup, onDismiss: { session.isRunSetupOpen = false }) { entry in
            RunSetupCover(session: session, starts: starts.model, entry: entry, onClose: closeSetup)
        }
        .closesForNewScreen(Binding(get: { setup != nil }, set: { if !$0 { closeSetup() } }))
        .onChange(of: setup?.id) { if setup != nil { session.isRunSetupOpen = true } }
        .onChange(of: RunOpener.shared.request, initial: true) {
            guard let id = RunOpener.shared.take(for: session.account) else { return }
            path = [RunRoute(id: id)]
        }
    }

    private func closeSetup() {
        // Before the screen goes: what ends later is news.
        starts.model.screenClosed()
        setup = nil
    }
}

private struct RunRoute: Hashable {
    let id: String
}

/// Keeps the stores of one opened run for as long as its page is open.
private struct RunPage: View {
    @State private var store: RunDetailStore
    @State private var repeatStore: RunRepeatStore
    @State private var consent: AIConsentPrompt
    private let session: AppSession
    private let onCopied: (String) -> Void

    init(
        runID: String, connection: SignedInRunsConnection, session: AppSession, onCopied: @escaping (String) -> Void
    ) {
        self.session = session
        let consent = AIConsentPrompt(model: session.consent)
        _consent = State(initialValue: consent)
        _store = State(initialValue: RunDetailStore(
            RunDetailModel(runID: runID, connection: connection, me: session.account.email), consent: consent))
        _repeatStore = State(initialValue: RunRepeatStore(
            RunRepeatModel(runID: runID, connection: session.setupConnection), consent: consent))
        self.onCopied = onCopied
    }

    var body: some View {
        RunDetailScreen(store: store, repeatStore: repeatStore, onCopied: onCopied)
            .aiConsentSheet(consent)
            .notificationTarget(.run(store.model.runID), in: session)
            .onChange(of: store.state.run?.status.isActive == true, initial: true) { _, isActive in
                if isActive { session.activeRunOpened() }
            }
    }
}
