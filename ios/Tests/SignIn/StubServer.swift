import Foundation
import SkynetCore
@testable import Skynet


/// Answers each path with a fixed answer. Without one, the call gets no answer.
actor StubServer: SessionTransport {
    private var answers: [String: (Int, String)] = [
        "/mobile/config": (200, #"{"minimum_version": null}"#),
        "/desktop/link/email/start": (200, "{}"),
        "/desktop/link/email/verify": (200, #"{"code": "link"}"#),
        "/desktop/link/token": (
            200,
            """
            {"access_token": "access", "expires_in": 3600, "refresh_token": "refresh", "link_id": "dl_1",
             "account": {"email": "person@example.com", "name": "Person"}}
            """
        ),
        "/desktop/link/revoke": (200, "{}"),
        "/billing/wallet": (200, #"{"balance_cents": 1234}"#),
    ]
    private(set) var paths: [String] = []
    private var isHeld: Set<String> = []
    private var held: [String: [CheckedContinuation<(Int, String)?, Never>]] = [:]

    func set(_ path: String, _ status: Int, _ body: String) { answers[path] = (status, body) }
    func drop(_ path: String) { answers[path] = nil }

    /// Keeps the next calls of `path` open until `answer` ends each one, in any order.
    func hold(_ path: String) { isHeld.insert(path) }

    /// Waits until `count` calls of `path` are open.
    func waitForHeld(_ path: String, _ count: Int) async {
        while (held[path]?.count ?? 0) < count { await Task.yield() }
    }

    /// Ends a held call. Nil means that no answer arrives.
    func answer(_ path: String, call: Int, _ answer: (Int, String)?) { held[path]?[call].resume(returning: answer) }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        paths.append(request.path)
        let answer: (Int, String)?
        if isHeld.contains(request.path) {
            answer = await withCheckedContinuation { held[request.path, default: []].append($0) }
        } else {
            answer = answers[request.path]
        }
        guard let (status, body) = answer else { throw URLError(.timedOut) }
        return SessionResponse(status: status, body: Data(body.utf8))
    }
}

final class StubStore: TokenStore, InstallMarker, @unchecked Sendable {
    struct Locked: Error {}

    private let lock = NSLock()
    private var data: Data?
    private var locked = false
    private var installed: Bool

    init(data: Data? = nil, isSet: Bool = true) {
        self.data = data
        installed = isSet
    }

    var isLocked: Bool {
        get { lock.withLock { locked } }
        set { lock.withLock { locked = newValue } }
    }
    var saved: Data? { lock.withLock { data } }

    var isSet: Bool { lock.withLock { installed } }
    func set() { lock.withLock { installed = true } }

    func load() throws -> Data? {
        try lock.withLock {
            if locked { throw Locked() }
            return data
        }
    }
    func save(_ data: Data) { lock.withLock { self.data = data } }
    func clear() throws {
        try lock.withLock {
            if locked { throw Locked() }
            data = nil
        }
    }
}

@MainActor
struct Launch {
    let server: StubServer
    let store: StubStore
    let model: AppModel

    /// Another launch with the same `store` is the app after a restart.
    init(server: StubServer = StubServer(), store: StubStore = StubStore(), version: String = "1.0.0") {
        self.server = server
        self.store = store
        let session = PhoneSession(transport: server, store: store, install: store)
        let client = PhoneClient(redirectURI: "skynet-ios://link/callback", deviceName: "iPhone")
        model = AppModel(
            environment: AppEnvironment(
                transport: server,
                session: session,
                makeSignInFlow: { SignInFlow(transport: server, session: session, client: client) },
                appVersion: version
            )
        )
    }

    /// Runs `body` while the model follows the session, as `RootView` does.
    func run(_ body: () async throws -> Void) async rethrows {
        let follower = Task { await model.followSession() }
        defer { follower.cancel() }
        try await body()
    }

    func signIn() async throws {
        await model.start()
        try await wait { model.screen == .signIn }
        let signIn = model.signIn!
        signIn.email = "person@example.com"
        await signIn.submitEmail()
        await signIn.submitCode("123456")
        try await wait { model.screen == .tabs }
    }

    func wait(_ condition: () -> Bool) async throws {
        for _ in 0..<1000 where !condition() { try await Task.sleep(for: .milliseconds(2)) }
        if !condition() { throw URLError(.timedOut) }
    }
}
