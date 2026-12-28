import Observation
import SkynetCore
import SkynetUI
import SwiftUI

/// Lets SwiftUI follow a `GitHubConnectModel`.
@MainActor @Observable
final class GitHubConnectStore {
    private(set) var state: GitHubConnectModel.State
    @ObservationIgnored let model: GitHubConnectModel

    init(_ model: GitHubConnectModel) {
        self.model = model
        state = model.state
        model.onChange = { [weak self] in self?.state = $0 }
    }
}

/// Connects GitHub from a screen that needs a repository. It goes below the text that says why.
struct GitHubConnectButton: View {
    let onConnected: () async -> Void
    @Environment(\.setupConnection) private var connection
    @State private var store: GitHubConnectStore?
    @State private var sheet = GitHubSheet()

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.sm) {
            if let notice = store?.state.notice {
                SkynetBanner(Localized.setup(notice.text), kind: notice == .cancelled ? .info : .warning)
            }
            if store?.state.isBusy == true {
                SetupLoading()
            } else {
                SkynetButton(Localized.setup("connect.title"), icon: .githubLogo) { run { await $0.signIn() } }
                if store?.state.offersCheck == true {
                    SkynetButton(Localized.setup("connect.check"), kind: .secondary) { run { await $0.check() } }
                }
            }
        }
        .closesForNewScreen(sheet.isOpen)
    }

    private func run(_ work: @escaping @MainActor (GitHubConnectModel) async -> Void) {
        guard let connection, let callback = GitHubCallback(urlScheme: AppConfiguration.current.urlScheme)
        else { return }
        let store = store ?? GitHubConnectStore(
            GitHubConnectModel(connection: connection, callback: callback, sheet: sheet))
        self.store = store
        Task {
            await work(store.model)
            if store.state.isConnected == true { await onConnected() }
        }
    }
}

private struct SetupConnectionKey: EnvironmentKey {
    static let defaultValue: (any RunSetupConnection)? = nil
}

extension EnvironmentValues {
    /// The run setup routes of the signed-in person. Each tab root that needs them sets it.
    var setupConnection: (any RunSetupConnection)? {
        get { self[SetupConnectionKey.self] }
        set { self[SetupConnectionKey.self] = newValue }
    }
}
