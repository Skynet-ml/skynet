/// Keeps the server's device equal to the account, token, language and permission of this phone.
///
/// One request runs at a time, and each request names its account. When something changes during
/// a request, the next request starts after it. So the newest state is always the last one sent.
public actor DeviceRegistrar {
    private struct Registration: Equatable {
        let account: SessionAccount
        let device: PushDevice
    }

    private enum Step: Equatable {
        case register(Registration)
        case remove(SessionAccount)
    }

    private let transport: any NotificationTransport
    private let system: any NotificationSystem
    private let store: any NotificationStore
    private let environment: PushDevice.Environment
    private let appVersion: String
    /// Fixed: iOS starts the app again after a change of its language, and each start registers again.
    private let locale: String

    private var account: SessionAccount?
    /// The session that `signOut` ends now, until it ended or another one began.
    private var leaving: SessionAccount?
    private var token: String?
    private var allowed: Bool?
    private var registered: Registration?
    private var worker: Task<Void, Never>?
    private var request: Task<Void, any Error>?

    public init(
        transport: any NotificationTransport, system: any NotificationSystem, store: any NotificationStore,
        environment: PushDevice.Environment, appVersion: String, locale: String
    ) {
        self.transport = transport
        self.system = system
        self.store = store
        self.environment = environment
        self.appVersion = appVersion
        self.locale = locale
    }

    /// Call after a sign-in, and at each start with a kept session.
    public func signedIn(_ account: SessionAccount) async {
        if self.account != account { request?.cancel() }
        if let owner = store.deviceOwner, owner != account.email {
            system.removeDelivered()
            store.deviceOwner = nil
        }
        self.account = account
        leaving = nil
        await refresh()
    }

    public func tokenChanged(_ token: String) {
        self.token = token
        reconcile()
    }

    /// Call when the app comes to the front or the network returns. Reads the permission again
    /// and repeats a failed request.
    public func refresh() async {
        guard account != nil else { return }
        let allowed = await system.authorization() == .allowed
        self.allowed = allowed
        if allowed { await system.registerForRemoteNotifications() }
        reconcile()
    }

    /// Removes the device, then revokes the link. After a failed removal the link is still
    /// revoked: the person must be able to sign out, and the server drops the device of a revoked link.
    ///
    /// When `revokeLink` throws, the person is still signed in. Then the notifications on the phone stay, and the
    /// device registers again.
    public func signOut<Value: Sendable>(
        revokeLink: @Sendable () async throws -> Value
    ) async rethrows -> Value {
        let ending = account
        leaving = ending
        account = nil
        request?.cancel()
        // A registration that arrives after the removal would bring the device back.
        await worker?.value
        if let ending, store.deviceOwner == ending.email {
            try? await NotificationClient(transport: transport, account: ending).removeDevice()
        }
        if account == nil { registered = nil }
        do {
            let value = try await revokeLink()
            if let ending, leaving == ending { sessionEnded() }
            return value
        } catch {
            if let ending, leaving == ending { await signedIn(ending) }
            throw error
        }
    }

    /// The session is gone, so no request can succeed. The owner and the delivered notifications stay:
    /// a tap can still open its target after the same person signs in. They go after a sign-out and with a
    /// deleted account.
    ///
    /// In a sign-out this comes before the server answers the revoke. That answer can be slow, and another person
    /// can sign in while it is open.
    public func sessionEnded(accountDeleted: Bool = false) {
        let isSignOut = leaving != nil
        (account, leaving) = (nil, nil)
        registered = nil
        request?.cancel()
        system.setBadge(0)
        guard accountDeleted || isSignOut else { return }
        store.deviceOwner = nil
        system.removeDelivered()
    }

    /// Waits until no request runs.
    func settled() async {
        while let worker { await worker.value }
    }

    private func reconcile() {
        guard worker == nil else { return }
        worker = Task { await run() }
    }

    private func run() async {
        var failed: Step?
        while let step = nextStep(), step != failed {
            // A separate task, so that a cancel stops this request and not the next one.
            let request = Task { try await perform(step) }
            self.request = request
            do {
                try await request.value
                finish(step)
            } catch {
                failed = step
            }
            self.request = nil
        }
        worker = nil
    }

    private func nextStep() -> Step? {
        guard let account, let allowed else { return nil }
        guard allowed else {
            return store.deviceOwner == account.email ? .remove(account) : nil
        }
        guard let token else { return nil }
        let wanted = Registration(
            account: account,
            device: PushDevice(token: token, environment: environment, locale: locale, appVersion: appVersion))
        return wanted == registered ? nil : .register(wanted)
    }

    private func perform(_ step: Step) async throws {
        switch step {
        case .register(let wanted):
            // Before the request: a push can arrive before the answer does.
            if account == wanted.account { store.deviceOwner = wanted.account.email }
            try await NotificationClient(transport: transport, account: wanted.account)
                .registerDevice(wanted.device)
        case .remove(let account):
            try await NotificationClient(transport: transport, account: account).removeDevice()
        }
    }

    private func finish(_ step: Step) {
        switch step {
        case .register(let done):
            registered = done
        case .remove(let done):
            registered = nil
            if store.deviceOwner == done.email { store.deviceOwner = nil }
        }
    }
}
