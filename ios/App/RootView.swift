import SkynetUI
import SwiftUI

/// Shows the screen that `AppModel` picks.
struct RootView: View {
    let model: AppModel
    @State private var connectivity = Connectivity()
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        screen
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(ColorTokens.background.color)
            .safeAreaInset(edge: .top, spacing: 0) {
                if connectivity.isOffline {
                    SkynetBanner(Localized.text("mobile.offline.banner"), kind: .warning)
                        .padding(.horizontal, SpacingTokens.lg)
                        .padding(.bottom, SpacingTokens.sm)
                }
            }
            .environment(connectivity)
            .task { await model.followSession() }
            .task { await connectivity.follow(Connectivity.changes()) }
            .onChange(of: scenePhase, initial: true) {
                if scenePhase == .background { model.signedIn?.computers.enteredBackground() }
                if scenePhase == .inactive { model.signedIn?.computers.leftFront() }
                guard scenePhase == .active else { return }
                Task { await model.signedIn?.computers.returnedToFront() }
                Task { await model.appBecameActive() }
                Task { await model.push.refresh() }
            }
            .onChange(of: connectivity.isOffline) {
                if !connectivity.isOffline { Task { await model.push.refresh() } }
            }
    }

    @ViewBuilder private var screen: some View {
        switch model.screen {
        case .starting:
            ProgressView().accessibilityLabel(Localized.text("mobile.common.loading"))
        case .startFailed:
            ScrollView {
                SkynetEmptyState(
                    icon: .lock,
                    title: Localized.text("errors.generic"),
                    actionTitle: Localized.text("mobile.common.retry")
                ) { Task { await model.start() } }
            }
        case .updateRequired:
            ScrollView {
                SkynetEmptyState(
                    icon: .arrowCircleUp,
                    title: Localized.text("mobile.update.title"),
                    message: Localized.text("mobile.update.message")
                )
            }
            .accessibilityIdentifier("update-required")
        case .signIn:
            if let signIn = model.signIn { SignInView(model: signIn, notice: model.notice) }
        case .tabs:
            if let session = model.signedIn {
                TabsView(session: session, signOut: model.signOut)
                    // A new sign-in starts with new screens.
                    .id(session.account)
                    .pushPrompt(model.push.prompt, isHeld: session.isRunSetupOpen)
                    .closesCovers(session.openedTargets)
            }
        }
    }
}
