import SkynetCore
import SkynetUI
import SwiftUI

/// One opening of the run setup. Two openings of the same chat are two entries.
struct RunSetupEntry: Identifiable {
    let id = UUID()
    /// A chat that already has a setup or an open start. `nil` starts a new setup.
    let conversationID: String?
}

/// The run setup of the signed-in person, over the tabs. A started run opens in the Runs tab.
struct RunSetupCover: View {
    @State private var model: RunSetupScreenModel
    private let session: AppSession
    private let onClose: () -> Void

    init(session: AppSession, conversationID: String?, onClose: @escaping () -> Void) {
        guard let callback = GitHubCallback(urlScheme: AppConfiguration.current.urlScheme) else {
            fatalError("The server does not know the URL scheme of this app")
        }
        self.session = session
        self.onClose = onClose
        let host = AppConfiguration.current.apiBaseURL
        let chat = RunSetupChatStore {
            ChatPages(host: host, connection: ChatRoot.connection(session, host))
        }
        _model = State(initialValue: RunSetupScreenModel(
            connection: session.setupConnection, callback: callback, sheet: GitHubSheet(), chat: chat,
            store: RunSetupStore(account: session.account.email), conversationID: conversationID))
    }

    var body: some View {
        RunSetupView(
            model: model, balance: session.balance, onClose: onClose,
            onOpenRun: { id in
                onClose()
                session.openRun(id)
            }
        )
        // The chat's list of repositories can connect GitHub too.
        .environment(\.setupConnection, session.setupConnection)
    }
}

extension AppSession {
    /// The routes of the run setup, for this sign-in only.
    var setupConnection: any RunSetupConnection {
        #if DEVELOPMENT
        if let fake = RunSetupFakeServer.launched { return fake }
        #endif
        return SignedInRunSetupConnection(client: client)
    }
}

/// Leads back to a start that got no answer.
struct OpenStartBanner: View {
    let onOpen: () -> Void

    var body: some View {
        SkynetBanner(
            Localized.setup("pending.text"), kind: .warning, actionTitle: Localized.setup("pending.open"),
            action: onOpen
        )
        .padding(.horizontal, SpacingTokens.lg)
        .padding(.bottom, SpacingTokens.sm)
        .background(ColorTokens.background.color)
    }
}
