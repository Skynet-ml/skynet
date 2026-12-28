import SkynetCore
import SkynetUI
import SwiftUI

/// Step 1: the connection to GitHub.
struct ConnectStepView: View {
    let state: GitHubConnectModel.State
    let model: GitHubConnectModel

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            if let notice = state.notice {
                SkynetBanner(Localized.setup(notice.text), kind: notice == .cancelled ? .info : .warning)
            } else if state.isExpired {
                SkynetBanner(Localized.setup("connect.expired"), kind: .warning)
            }
            if state.isBusy || (state.isConnected == nil && state.notice == nil) {
                SetupLoading()
            } else if state.isConnected == nil {
                // The first check failed, so a sign-in can be needless.
                SkynetButton(Localized.text("mobile.common.retry"), icon: .arrowClockwise) { check() }
            } else {
                SkynetText(Localized.setup("connect.body"), color: ColorTokens.text2)
                if state.canSignIn {
                    SkynetButton(Localized.setup("connect.title"), icon: .githubLogo) {
                        Task { await model.signIn() }
                    }
                } else {
                    SkynetBanner(Localized.setup("connect.unavailable"), kind: .warning)
                }
                if state.offersCheck {
                    SkynetButton(Localized.setup("connect.check"), kind: .secondary) { check() }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func check() {
        Task { await model.check() }
    }
}
