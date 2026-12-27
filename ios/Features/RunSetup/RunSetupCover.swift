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
        _model = State(initialValue: RunSetupScreenModel(
            connection: SignedInRunSetupConnection(client: session.client), callback: callback, sheet: GitHubSheet(),
            chat: NoSetupChat(), store: RunSetupStore(account: session.account.email),
            conversationID: conversationID))
    }

    var body: some View {
        RunSetupView(
            model: model, onClose: onClose,
            onOpenRun: { id in
                onClose()
                session.openRun(id)
            }
        ) { _ in
            // SKY-1713: the chat with this id goes here.
            SkynetEmptyState(icon: .chatCircle, title: Localized.setup("goal.title"))
        }
    }
}

/// SKY-1713 replaces it with the sender of the chat. Until then, the goal step says that the send failed.
private struct NoSetupChat: RunSetupChat {
    func begin(_ brief: RunSetupBrief) async throws -> String {
        throw RunSetupFailure.refused(status: 501, code: nil)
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
