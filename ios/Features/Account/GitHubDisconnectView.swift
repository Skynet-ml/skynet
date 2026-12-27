import Observation
import SkynetCore
import SkynetUI
import SwiftUI

/// The row in Account that disconnects GitHub, with its confirmation.
struct GitHubDisconnectRow: View {
    let session: AppSession
    @State private var isShown = false

    var body: some View {
        SkynetListRow(Localized.setup("disconnect.title"), icon: .githubLogo) { isShown = true }
            .accessibilityIdentifier("disconnect-github")
            .skynetSheet(Localized.setup("disconnect.title"), isPresented: $isShown) {
                GitHubDisconnectView(
                    store: GitHubDisconnectStore(
                        GitHubDisconnectModel(
                            connection: SignedInRunSetupConnection(client: session.client),
                            me: session.account.email)))
            }
    }
}

/// Lets SwiftUI follow a `GitHubDisconnectModel`.
@MainActor @Observable
final class GitHubDisconnectStore {
    private(set) var state: GitHubDisconnectModel.State
    @ObservationIgnored let model: GitHubDisconnectModel

    init(_ model: GitHubDisconnectModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}

private struct GitHubDisconnectView: View {
    // The sheet makes its content again with each change of the row; the first store stays.
    @State var store: GitHubDisconnectStore

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.lg) {
            if let problem = store.state.problem {
                SkynetBanner(Localized.setup(problem.text), kind: .error)
            }
            switch store.state.prompt {
            case nil, .loading:
                SetupLoading()
            case .notConnected:
                SkynetText(Localized.setup("disconnect.done"))
            case .runsUnknown:
                SkynetText(Localized.setup("disconnect.body"))
                SkynetBanner(Localized.setup("disconnect.runs_unknown"), kind: .warning)
                confirm
            case .ready(let runs):
                SkynetText(Localized.setup("disconnect.body"))
                if runs.isEmpty {
                    SkynetText(Localized.setup("disconnect.no_runs"), color: ColorTokens.text2)
                } else {
                    SkynetText(Localized.setup("disconnect.runs"), style: TypeTokens.heading)
                    LazyVStack(alignment: .leading, spacing: 0) {
                        ForEach(runs) { SkynetListRow($0.name ?? leftToRight($0.id)) }
                    }
                }
                confirm
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await store.model.ask() }
    }

    @ViewBuilder private var confirm: some View {
        if store.state.isBusy {
            SetupLoading()
        } else {
            SkynetButton(Localized.setup("disconnect.title"), kind: .destructive) {
                Task { await store.model.confirm() }
            }
        }
    }
}
