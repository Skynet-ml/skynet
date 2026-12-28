import Foundation
import SkynetCore

/// Joins the notifications with the session and the screens. There is one for each start of the app.
@MainActor final class PushCenter {
    let transport: any NotificationTransport
    let system: any NotificationSystem
    let permission: PushPermission
    let prompt: PushPromptModel

    private let store: any NotificationStore
    private let registrar: DeviceRegistrar
    private weak var session: AppSession?
    private var pending = PendingPush()
    /// The last tap wins, so only one of the two waits.
    private var pendingComputer: (target: ComputerPushTarget, owner: String?)?
    private var visible: PushTarget?
    /// How many views of `visible` are on the screen.
    private var visibleViews = 0

    init(environment: AppEnvironment) {
        transport = SignedInNotificationTransport(session: environment.session, transport: environment.transport)
        system = environment.notificationSystem
        store = environment.notificationStore
        registrar = DeviceRegistrar(
            transport: transport, system: system, store: store,
            environment: Self.deviceEnvironment, appVersion: environment.appVersion,
            locale: Bundle.main.preferredLocalizations.first ?? "en")
        permission = PushPermission(system: system, store: store, registrar: registrar)
        prompt = PushPromptModel(permission: permission)
    }

    private static var deviceEnvironment: PushDevice.Environment {
        #if targetEnvironment(simulator)
        .sandbox
        #else
        PushDevice.Environment(
            profile: Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision")
                .flatMap { try? Data(contentsOf: $0) })
        #endif
    }

    // MARK: Session

    /// Call after a sign-in, and at a start with a kept session.
    func signedIn(_ session: AppSession) async {
        self.session = session
        openPending()
        Task { await session.inbox.refresh() }
        await registrar.signedIn(session.account)
    }

    /// Call for each end of a session, with the session that ended.
    func signedOut(_ ended: AppSession?, accountDeleted: Bool) async {
        session = nil
        visible = nil
        await ended?.inbox.close()
        await prompt.closed()
        await registrar.sessionEnded(accountDeleted: accountDeleted)
    }

    /// Removes the device from the server, then runs `revokeLink`.
    func signOut<Value: Sendable>(revokeLink: @Sendable () async throws -> Value) async rethrows -> Value {
        try await registrar.signOut(revokeLink: revokeLink)
    }

    /// Call when the app comes to the front and when the network returns.
    func refresh() async {
        async let device: Void = registrar.refresh()
        if let visible {
            // A push can have come for it while the app was not in front.
            await session?.inbox.opened(visible)
        } else {
            await session?.inbox.refresh()
        }
        await device
    }

    // MARK: Screens

    /// A good time to ask for notifications came in this session. An answer of the server can be late, so the
    /// session can be over: then nobody is asked.
    func reached(_ moment: PushPermission.Moment, in session: AppSession) async {
        guard session === self.session else { return }
        await prompt.reached(moment) { await session.pushSettings.canSend() }
        if session !== self.session { await prompt.closed() }
    }

    /// The chat or run of a visible screen changed. The new one comes first, so that a push between them has no banner.
    func screenChanged(from old: PushTarget?, to new: PushTarget?) {
        if let new { appeared(new) }
        if let old { disappeared(old) }
    }

    private func appeared(_ target: PushTarget) {
        visibleViews = visible == target ? visibleViews + 1 : 1
        visible = target
        Task { [session] in await session?.inbox.opened(target) }
    }

    private func disappeared(_ target: PushTarget) {
        // The next screen, or a new part of the same one, can appear before this one goes.
        guard visible == target else { return }
        visibleViews -= 1
        if visibleViews == 0 { visible = nil }
    }

    // MARK: iOS

    func tokenChanged(_ token: Data) {
        Task { await registrar.tokenChanged(PushDevice.hex(token)) }
    }

    /// A push arrived while the app is in front.
    /// - Returns: Whether iOS shows it.
    func arrived(_ target: PushTarget) -> Bool {
        let isVisible = target == visible
        Task { [session] in
            if isVisible { await session?.inbox.opened(target) } else { await session?.inbox.refresh() }
        }
        return target.showsBanner(visible: visible, owner: store.deviceOwner, account: session?.account)
    }

    /// A push of a computer arrived while the app is in front. The computer sends none to a phone that follows the chat.
    /// - Returns: Whether iOS shows it.
    func arrived(_ target: ComputerPushTarget) -> Bool {
        guard let session else { return false }
        return store.deviceOwner == session.account.email
    }

    /// The person tapped a push. Without a session the target waits for the sign-in.
    func tapped(_ target: PushTarget) {
        pendingComputer = nil
        pending.tapped(target, owner: store.deviceOwner)
        openPending()
    }

    func tapped(_ target: ComputerPushTarget) {
        pending = PendingPush()
        pendingComputer = (target, store.deviceOwner)
        openPending()
    }

    private func openPending() {
        if let session, let (target, owner) = pendingComputer {
            pendingComputer = nil
            if owner == session.account.email { session.open(target) }
            // As in `PendingPush`: without a known owner, the Inbox opens.
            if owner == nil { session.open(.inbox) }
            return
        }
        guard let session, let target = pending.take(for: session.account) else { return }
        session.open(target)
    }
}

extension AppSession {
    /// Without a network, the balance and the notification settings fail together. Then the balance has the one
    /// button for both. Each other failure has its own cause and its own button.
    var settingsHaveOwnRetry: Bool { balance.failure != .offline }

    func retryBalance() async {
        let isForBoth = !settingsHaveOwnRetry && pushSettings.status == .failed
        async let balance: Void = balance.load()
        if isForBoth { await pushSettings.retry() }
        await balance
    }

    /// Opens the screen of a notification.
    func open(_ target: PushTarget) {
        openedTargets += 1
        switch target {
        case .run(let id): openRun(id)
        case .chat(let id): openChat(id)
        case .inbox: tab = .inbox
        }
    }

    /// Opens the chat of a computer. The Chat tab shows what `computerPush` says, after Face ID.
    func open(_ target: ComputerPushTarget) {
        openedTargets += 1
        tab = .chat
        Task { await computerPush.open(target) }
    }

    /// Call after the server took a turn that the person sent. The first time, the app asks for notifications.
    func chatTurnStarted() {
        Task { await push.reached(.chatTurnStarted, in: self) }
    }

    /// Call when a run that works now is on the screen.
    func activeRunOpened() {
        Task { await push.reached(.activeRunOpened, in: self) }
    }
}
