import Foundation
import Observation
import SkynetCore

/// Decides which screen the app shows.
@MainActor @Observable
final class AppModel {
    enum Screen: Equatable {
        case starting
        /// The saved session cannot be read now.
        case startFailed
        case updateRequired
        case signIn
        case tabs
    }

    /// What the sign-in screen says about the last session.
    enum Notice: Equatable {
        case revoked, expired, accountDeleted
        /// The phone is signed out, but the server did not confirm it.
        case linkNotRevoked
    }

    private(set) var isUpdateRequired = false
    private(set) var startFailed = false
    private(set) var signIn: SignInModel?
    private(set) var signedIn: AppSession? {
        didSet { oldValue?.consent.end() }
    }
    private(set) var notice: Notice?

    let push: PushCenter

    private let environment: AppEnvironment
    private var versionChecks = AnswerOrder()
    /// Counts the sign-ins since the start of the app.
    private var signIns = 0
    /// The sign-in that `signOut` ends now.
    private var signingOut: Int?

    init(environment: AppEnvironment) {
        self.environment = environment
        push = PushCenter(environment: environment)
    }

    var screen: Screen {
        if isUpdateRequired { return .updateRequired }
        if signedIn != nil { return .tabs }
        if signIn != nil { return .signIn }
        return startFailed ? .startFailed : .starting
    }

    /// Follows the session until the task ends. Run it one time.
    func followSession() async {
        for await state in await environment.session.states() {
            switch state {
            case .signedIn(let account):
                signIns += 1
                signIn = nil
                notice = nil
                let session = AppSession(account: account, environment: environment, push: push)
                signedIn = session
                await push.signedIn(session)
            case .signedOut(let reason):
                let ended = signedIn
                // After a lost link the same person comes back, and an open start must not run a second time.
                if let ended, reason == nil || reason == .accountDeleted {
                    RunSetupStore(account: ended.account.email).removeAll()
                    // A new pairing replaces the item, and a phone without a link cannot use an old one.
                    try? ended.computers.signOut()
                } else {
                    ended?.computers.disconnect()
                }
                signedIn = nil
                signIn = SignInModel(flow: environment.makeSignInFlow())
                // Without a reason the person signed out, and `signOut` can have set a notice before.
                if let reason { notice = Notice(reason) }
                await push.signedOut(ended, accountDeleted: reason == .accountDeleted)
            }
        }
    }

    /// Run it each time the app comes to the front, also at the first start.
    func appBecameActive() async {
        async let version: Void = checkVersion()
        if let signedIn {
            // The only call with the token on a return: it also finds out that the phone was removed meanwhile.
            await signedIn.balance.load()
        } else {
            // The tabs load the balance when they appear.
            await start()
        }
        await version
    }

    /// Reads the saved session. On a locked phone this fails, so run it again when the app comes to the front.
    func start() async {
        do {
            try await environment.session.start()
            startFailed = false
        } catch {
            startFailed = true
        }
    }

    /// Runs beside the start and never delays it.
    func checkVersion() async {
        let number = versionChecks.start()
        let answer = await MinimumVersionCheck(transport: environment.transport)
            .updateIsRequired(installed: environment.appVersion)
        // A failed check tells nothing, so the last answer stays.
        guard let answer, versionChecks.accepts(number) else { return }
        isUpdateRequired = answer
    }

    /// - Returns: False when the phone could not delete the session, so the person is still signed in.
    func signOut() async -> Bool {
        let ending = signIns
        // A second tap while the device is removed must not revoke the link before that.
        guard signingOut != ending else { return true }
        signingOut = ending
        do {
            let isRevoked = try await push.signOut { [session = environment.session] in try await session.signOut() }
            // The answer can come late, after the person signed in again.
            if !isRevoked, signIns == ending { notice = .linkNotRevoked }
            return true
        } catch {
            signingOut = nil
            return false
        }
    }
}

extension AppModel.Notice {
    fileprivate init(_ reason: SessionState.SignOutReason) {
        switch reason {
        case .revoked: self = .revoked
        case .expired: self = .expired
        case .accountDeleted: self = .accountDeleted
        }
    }

    var textKey: String {
        switch self {
        case .revoked: "mobile.signin.notice.revoked"
        case .expired: "errors.session_expired"
        case .accountDeleted: "mobile.signin.notice.account_deleted"
        case .linkNotRevoked: "mobile.signin.notice.link_not_revoked"
        }
    }
}
