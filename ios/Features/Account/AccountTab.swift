import SkynetCore
import SkynetUI
import SwiftUI

/// The root of the Account tab.
struct AccountTab: View {
    let session: AppSession
    let signOut: @MainActor () async -> Bool

    private enum Sheet: String, Identifiable {
        case licenses, consent, computers, export, delete
        var id: Self { self }
    }

    @State private var sheet: Sheet?
    @State private var asksSignOut = false
    @State private var signOutFailed = false
    @State private var isSigningOut = false
    @Environment(\.openURL) private var openURL

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    if signOutFailed { StepFailure(textKey: "errors.generic") }
                    SkynetListRow(Localized.text("mobile.signin.email"), detail: session.account.email, icon: .user)
                    BalanceRow(balance: session.balance) { Task { await session.retryBalance() } }
                    ProviderKeysRow(session: session)
                    Divider()
                    PushSettingsView(model: session.pushSettings, hasOwnRetry: session.settingsHaveOwnRetry)
                    Divider()
                    SkynetListRow(Localized.text("mobile.account.language"), value: language, icon: .globe) {
                        if let settings = URL(string: UIApplication.openSettingsURLString) { openURL(settings) }
                    }
                    SkynetListRow(
                        Localized.text("mobile.account.version"), value: Bundle.main.shortVersion, icon: .info)
                    Divider()
                    SkynetListRow(
                        Localized.text("mobile.account.contact"), detail: Self.supportEmail, icon: .envelope
                    ) { openURL(Self.supportURL) }
                    LegalLinks()
                    SkynetListRow(Localized.text("mobile.licenses.title"), icon: .scroll) { sheet = .licenses }
                    Divider()
                    GitHubDisconnectRow(session: session)
                    AIConsentRow(model: session.consent) { sheet = .consent }
                    SkynetListRow(Localized.text("mobile.computers.title"), icon: .desktop) { sheet = .computers }
                        .accessibilityIdentifier("computers")
                    SkynetListRow(Localized.text("mobile.account.export"), icon: .downloadSimple) { sheet = .export }
                    SkynetListRow(Localized.text("mobile.account.sign_out"), icon: .signOut) { asksSignOut = true }
                        .accessibilityIdentifier("sign-out")
                    SkynetListRow(Localized.text("mobile.delete_account.title"), icon: .trash) { sheet = .delete }
                        .accessibilityIdentifier("delete-account")
                    #if DEVELOPMENT
                    DevelopmentMenu()
                    #endif
                }
                .padding(SpacingTokens.lg)
            }
            .disabled(isSigningOut)
            .overlay { if isSigningOut { WorkingIndicator() } }
            .background(ColorTokens.background.color)
            .navigationTitle(Localized.text("mobile.nav.account"))
            .refreshable {
                async let balance: Void = session.balance.load()
                async let consent: Void = session.consent.load()
                _ = await (balance, consent)
            }
            .alert(Localized.text("mobile.account.sign_out_question"), isPresented: $asksSignOut) {
                Button(Localized.text("mobile.account.sign_out"), role: .destructive) {
                    Task {
                        isSigningOut = true
                        signOutFailed = await !signOut()
                        isSigningOut = false
                    }
                }
                Button(Localized.text("mobile.common.cancel"), role: .cancel) {}
            }
            .closesForNewScreen($asksSignOut)
            // `AccountDeletionView` closes itself: a deletion that runs must stay.
            .closesForNewScreen(
                Binding(get: { sheet != nil && sheet != .delete }, set: { if !$0 { sheet = nil } }))
            .sheet(item: $sheet) { sheet in
                switch sheet {
                case .licenses:
                    LicensesView()
                        .safeAreaInset(edge: .bottom, spacing: 0) {
                            SkynetButton(Localized.text("mobile.common.close"), kind: .plain) { self.sheet = nil }
                                .frame(maxWidth: .infinity)
                                .background(ColorTokens.background.color)
                        }
                case .consent:
                    AIConsentAccountView(
                        model: session.consent, running: RunningWorkModel(client: session.client)
                    ) { tab in
                        self.sheet = nil
                        session.tab = tab
                    }
                case .computers:
                    NavigationStack {
                        List { PairedComputersSection(model: session.computers) }
                            .toolbar {
                                ToolbarItem(placement: .cancellationAction) {
                                    Button(Localized.text("mobile.common.close")) { self.sheet = nil }
                                }
                            }
                    }
                case .export:
                    AccountExportView(model: AccountExportModel(client: session.client))
                case .delete:
                    AccountDeletionView(model: AccountDeletionModel(client: session.client)) {
                        self.sheet = nil
                        session.tab = .runs
                    }
                }
            }
        }
    }

    private static let supportEmail = "support@skynetml.com"
    private static let supportURL = URL(string: "mailto:\(supportEmail)")!

    /// The language of the texts, in that language. It is not always the language of the phone.
    private var language: String {
        guard let code = Bundle.main.preferredLocalizations.first else { return "" }
        return Locale(identifier: code).localizedString(forIdentifier: code) ?? code
    }
}

private struct BalanceRow: View {
    let balance: BalanceModel
    let retry: () -> Void

    var body: some View {
        if let failure = balance.failure {
            SkynetBanner(
                Localized.text(failure.textKey),
                kind: .warning,
                actionTitle: Localized.text("mobile.common.retry"),
                action: retry
            )
            .accessibilityIdentifier("balance-failure")
        }
        SkynetListRow(
            Localized.text("mobile.account.balance"),
            detail: balance.state == .empty ? Localized.text("mobile.balance.empty") : nil,
            value: balance.text(locale: Localized.locale)
                ?? (balance.failure == nil ? Localized.text("mobile.common.loading") : nil),
            icon: .wallet
        )
        .accessibilityIdentifier("balance")
    }
}
