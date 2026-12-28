import SkynetCore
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
    }

    var body: some View {
        NavigationStack(path: $path) {
            RunListScreen(store: list, balance: session.balance) { path = [RunRoute(id: $0.id)] }
                .aiConsentSheet(consent)
                .navigationDestination(for: RunRoute.self) { route in
                    RunPage(runID: route.id, connection: connection, session: session)
                        // Another run at the same place gets its own store.
                        .id(route)
                }
        }
        .onChange(of: RunOpener.shared.request, initial: true) {
            guard let id = RunOpener.shared.take(for: session.account) else { return }
            path = [RunRoute(id: id)]
        }
    }
}

private struct RunRoute: Hashable {
    let id: String
}

/// Keeps the store of one opened run for as long as its page is open.
private struct RunPage: View {
    @State private var store: RunDetailStore
    @State private var consent: AIConsentPrompt
    private let session: AppSession

    init(runID: String, connection: SignedInRunsConnection, session: AppSession) {
        self.session = session
        let consent = AIConsentPrompt(model: session.consent)
        _consent = State(initialValue: consent)
        _store = State(initialValue: RunDetailStore(
            RunDetailModel(runID: runID, connection: connection, me: session.account.email), consent: consent))
    }

    var body: some View {
        RunDetailScreen(store: store)
            .aiConsentSheet(consent)
            .notificationTarget(.run(store.model.runID), in: session)
            .onChange(of: store.state.run?.status.isActive == true, initial: true) { _, isActive in
                if isActive { session.activeRunOpened() }
            }
    }
}
