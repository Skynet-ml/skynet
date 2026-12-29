import Accessibility
import Observation
import SkynetCore
import SkynetUI
import SwiftUI

/// One opening of the run setup. Two openings of the same chat are two entries.
struct RunSetupEntry: Identifiable {
    let id = UUID()
    /// A chat that already has a setup or an open start. `nil` starts a new setup.
    let conversationID: String?
    /// The setup is not ready, so its chat opens and not its review.
    var opensChat = false
}

/// The run setup of the signed-in person, over the tabs. A started run opens in the Runs tab.
struct RunSetupCover: View {
    @State private var model: RunSetupScreenModel
    @State private var sheet: GitHubSheet
    @State private var consent: AIConsentPrompt
    private let session: AppSession
    private let onClose: () -> Void

    init(
        session: AppSession, starts: RunSetupStarts, entry: RunSetupEntry, onClose: @escaping () -> Void
    ) {
        guard let callback = GitHubCallback(urlScheme: AppConfiguration.current.urlScheme) else {
            fatalError("The server does not know the URL scheme of this app")
        }
        self.session = session
        self.onClose = onClose
        let sheet = GitHubSheet()
        _sheet = State(initialValue: sheet)
        let consent = AIConsentPrompt(model: session.consent)
        _consent = State(initialValue: consent)
        _model = State(initialValue: RunSetupScreenModel(
            connection: session.setupConnection, callback: callback, sheet: sheet,
            chat: RunSetupChatStore(pages: ChatPages.of(session)), starts: starts,
            conversationID: entry.conversationID, opensChat: entry.opensChat, consent: consent))
    }

    var body: some View {
        RunSetupView(
            model: model, session: session, onClose: onClose,
            onOpenRun: { id in
                onClose()
                session.openRun(id)
            }
        )
        .aiConsentSheet(consent)
        .closesForNewScreen(sheet.isOpen)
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

/// Lets SwiftUI follow the starts that go on without their screen.
@MainActor @Observable
final class RunSetupStartsStore {
    private(set) var shown: RunSetupStarts.Start?
    @ObservationIgnored let model: RunSetupStarts

    init(_ model: RunSetupStarts) {
        self.model = model
        shown = model.shown
        model.onChange = { [weak self] in self?.shown = $0 }
    }
}

/// Says how a start goes on or ended after its screen closed.
struct RunStartBanner: View {
    let start: RunSetupStarts.Start
    let onOpenSetup: () -> Void
    let onOpenRun: (String) -> Void
    let onDismiss: () -> Void

    var body: some View {
        let text = Localized.setup(start.status.text)
        Group {
            switch start.status {
            case .sending:
                SkynetBanner(text)
            case .noAnswer:
                SkynetBanner(
                    text, kind: .warning, actionTitle: Localized.setup("pending.open"), action: onOpenSetup)
            case .unfinished:
                SkynetBanner(
                    text, actionTitle: Localized.setup("continue"), onClose: onDismiss, action: onOpenSetup)
            case .started(let runID):
                SkynetBanner(
                    text, kind: .success, actionTitle: Localized.setup("start.open"), onClose: onDismiss
                ) { onOpenRun(runID) }
            case .refused:
                SkynetBanner(
                    text, kind: .warning, actionTitle: Localized.setup("pending.open"), onClose: onDismiss,
                    action: onOpenSetup)
            }
        }
        .padding(.horizontal, SpacingTokens.lg)
        .padding(.bottom, SpacingTokens.sm)
        .background(ColorTokens.background.color)
        .onChange(of: start) { _, start in
            AccessibilityNotification.Announcement(Localized.setup(start.status.text)).post()
        }
    }
}
