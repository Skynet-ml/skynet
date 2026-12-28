import Observation
import SkynetCore

/// One signed-in person. Each tab root gets it.
///
/// A feature makes its calls with `client`. It needs no token code: the client renews the token, and the app
/// goes to the sign-in screen when the link is revoked. Keep loaded content in memory only.
@MainActor @Observable
final class AppSession {
    enum Tab: Hashable, CaseIterable {
        case runs, chat, inbox, account
    }

    let client: SignedInClient
    let balance: BalanceModel
    /// A screen that starts AI work asks with `AIConsentPrompt`.
    let consent: AIConsentModel
    /// The Account page and the chats share it, so a chat knows at once that a key is gone.
    let keys: ProviderKeysModel
    let push: PushCenter
    let inbox: InboxModel
    let pushSettings: PushSettingsModel
    @ObservationIgnored private(set) lazy var computers = makeComputers()
    @ObservationIgnored private(set) lazy var computerPush = ComputerPushRoute(computers: computers)
    @ObservationIgnored private let environment: AppEnvironment
    /// A feature sets it to open another tab.
    var tab = Tab.runs
    /// Counts the screens that notifications opened. Each one closes the sheets that would cover it.
    var openedTargets = 0
    /// The run setup covers the tabs. A sheet of the tabs cannot open until it is gone.
    var isRunSetupOpen = false

    var account: SessionAccount { client.account }

    init(account: SessionAccount, environment: AppEnvironment, push: PushCenter) {
        self.environment = environment
        client = SignedInClient(account: account, session: environment.session, transport: environment.transport)
        balance = BalanceModel(client: client)
        consent = AIConsentModel(client: client)
        keys = ProviderKeysModel(client: client)
        self.push = push
        inbox = InboxModel(inbox: Inbox(account: account, transport: push.transport, system: push.system))
        pushSettings = PushSettingsModel(
            preferences: PushPreferences(account: account, transport: push.transport), permission: push.permission)
    }

    private func makeComputers() -> ComputersModel {
        let connection = ChatRoot.connection(self, AppConfiguration.current.apiBaseURL)
        return ComputersModel(
            services: .live(
                server: RemoteControlServer(requests: connection, streams: connection), account: account,
                item: environment.computerStore, maker: environment.computerKeys))
    }
}
