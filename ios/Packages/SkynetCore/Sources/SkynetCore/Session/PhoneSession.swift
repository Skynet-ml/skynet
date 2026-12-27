import Foundation

public struct SessionAccount: Codable, Hashable, Sendable {
    /// The id of the link. A new sign-in of the same person has another one.
    public let id: String
    public let email: String
    public let name: String

    public init(id: String, email: String, name: String) {
        self.id = id
        self.email = email
        self.name = name
    }
}

public enum SessionState: Equatable, Sendable {
    public enum SignOutReason: Equatable, Sendable {
        /// The link ended: someone removed it, or it reached its longest lifetime. The server gives no reason.
        case revoked
        /// The server does not accept the refresh token, for example after a long time without use.
        case expired
        case accountDeleted
    }

    /// The reason is nil when the person signed out or never signed in.
    case signedOut(SignOutReason?)
    case signedIn(SessionAccount)
}

public enum SessionError: Error, Equatable {
    case signedOut
    /// The server did not renew the session now. The session stays valid.
    case server(status: Int, code: String?)
}

/// What the token store holds.
struct StoredSession: Codable, Equatable {
    var accessToken: String
    var accessExpiresAt: Date
    var refreshToken: String
    var account: SessionAccount
    /// Set from before a refresh request until its new pair is saved. The server gives a new pair again
    /// for the same token and the same id, but reads another id as theft and revokes the link.
    var pendingRefreshID: String?

    init(_ tokens: LinkTokens, now: Date) {
        accessToken = tokens.accessToken
        accessExpiresAt = now.addingTimeInterval(TimeInterval(tokens.expiresIn))
        refreshToken = tokens.refreshToken
        account = SessionAccount(id: tokens.linkID, email: tokens.account.email, name: tokens.account.name)
    }
}

/// The one owner of the session tokens.
public actor PhoneSession {
    static let linkRevoked = "desktop.link_revoked"
    private static let invalidGrant = "desktop.invalid_grant"
    /// A token that expires sooner can expire on its way to the server.
    private static let expiryMargin: TimeInterval = 60

    private let transport: any SessionTransport
    private let store: any TokenStore
    private let install: any InstallMarker
    private let now: @Sendable () -> Date

    private var isLoaded = false
    private var stored: StoredSession?
    private var state = SessionState.signedOut(nil)
    private var refresh: Task<String, any Error>?
    private var refreshNumber = 0
    private var observers: [UUID: AsyncStream<SessionState>.Continuation] = [:]

    public init(
        transport: any SessionTransport,
        store: any TokenStore,
        install: any InstallMarker,
        now: @escaping @Sendable () -> Date = { Date() }
    ) {
        self.transport = transport
        self.store = store
        self.install = install
        self.now = now
    }

    /// Reads the saved session. It throws while the phone is locked: that is not a sign-out, so try again later.
    @discardableResult
    public func start() throws -> SessionState {
        if isLoaded { return state }
        // Load first. On a locked phone this throws, and the install marker can wrongly read as not set.
        let data = try store.load()
        if !install.isSet {
            try store.clear()
            install.set()
        } else if let data {
            stored = try? JSONDecoder().decode(StoredSession.self, from: data)
        }
        isLoaded = true
        publish(stored.map { .signedIn($0.account) } ?? .signedOut(nil))
        return state
    }

    /// The state now, when it is known, and each later change.
    public func states() -> AsyncStream<SessionState> {
        let (stream, continuation) = AsyncStream.makeStream(of: SessionState.self)
        let id = UUID()
        observers[id] = continuation
        continuation.onTermination = { [weak self] _ in
            Task { await self?.removeObserver(id) }
        }
        if isLoaded { continuation.yield(state) }
        return stream
    }

    /// Returns a token for the next API call, and renews it first when it is old.
    /// - Parameter sessionID: The id of the `SessionAccount` that makes the call. It fails for an earlier session.
    public func accessToken(of sessionID: String) async throws -> String {
        let stored = try current(sessionID)
        // An open refresh must end soon: the server repeats its answer for a limited time only.
        if stored.pendingRefreshID == nil,
            stored.accessExpiresAt.timeIntervalSince(now()) > Self.expiryMargin
        {
            return stored.accessToken
        }
        return try await renewedAccessToken()
    }

    /// Returns a token for the retry of an API call that got a 401.
    /// - Parameters:
    ///   - rejected: The token of that call.
    ///   - code: The error code of the answer. A revoked link ends the session.
    public func accessToken(of sessionID: String, replacing rejected: String, code: String?) async throws -> String {
        let stored = try current(sessionID)
        // A late answer to an older token says nothing about the present one.
        guard stored.accessToken == rejected else { return try await accessToken(of: sessionID) }
        if code == Self.linkRevoked {
            end(.revoked)
            throw SessionError.signedOut
        }
        return try await renewedAccessToken()
    }

    /// Signs out on this phone, then revokes the link on the server.
    /// - Returns: False when the server did not confirm. The link then stays in the web settings.
    @discardableResult
    public func signOut() async throws -> Bool {
        try start()
        guard let ending = stored else { return true }
        try store.clear()
        end(nil)
        let response = try? await transport.send(.revoke(token: ending.refreshToken))
        return response?.status == 200
    }

    /// Forgets the session after the server deleted the account and its links. A late answer for an earlier
    /// session changes nothing.
    public func accountWasDeleted(_ sessionID: String) {
        guard stored?.account.id == sessionID else { return }
        end(.accountDeleted)
    }

    func begin(_ tokens: LinkTokens) throws {
        try start()
        let session = StoredSession(tokens, now: now())
        try save(session)
        forgetRefresh()
        publish(.signedIn(session.account))
    }

    private func current(_ sessionID: String) throws -> StoredSession {
        try start()
        guard let stored, stored.account.id == sessionID else { throw SessionError.signedOut }
        return stored
    }

    private func renewedAccessToken() async throws -> String {
        if let refresh { return try await refresh.value }
        refreshNumber += 1
        let number = refreshNumber
        // Not a child of the caller: a cancelled caller must not stop the refresh that others wait for.
        let task = Task {
            defer { if number == refreshNumber { refresh = nil } }
            return try await renew()
        }
        refresh = task
        return try await task.value
    }

    private func renew() async throws -> String {
        guard var old = stored else { throw SessionError.signedOut }
        let refreshID = old.pendingRefreshID ?? UUID().uuidString.lowercased()
        if old.pendingRefreshID == nil {
            old.pendingRefreshID = refreshID
            try save(old)
        }
        let response = try await transport.send(.refresh(token: old.refreshToken, refreshID: refreshID))
        // The person can sign out, or sign in again, while the request is open.
        guard stored?.refreshToken == old.refreshToken else { throw SessionError.signedOut }
        if response.status == 200 {
            let new = StoredSession(try JSONDecoder().decode(LinkTokens.self, from: response.body), now: now())
            try save(new)
            return new.accessToken
        }
        let code = ServerProblem(body: response.body).code
        switch code {
        case Self.linkRevoked: end(.revoked)
        case Self.invalidGrant: end(.expired)
        default: throw SessionError.server(status: response.status, code: code)
        }
        throw SessionError.signedOut
    }

    /// Changes the memory only after the store has the value, so no unsaved token is ever used.
    private func save(_ session: StoredSession) throws {
        try store.save(JSONEncoder().encode(session))
        stored = session
    }

    private func end(_ reason: SessionState.SignOutReason?) {
        // When this fails, the next start loads a dead token, and the server refuses it again.
        try? store.clear()
        stored = nil
        forgetRefresh()
        publish(.signedOut(reason))
    }

    private func forgetRefresh() {
        refreshNumber += 1
        refresh = nil
    }

    private func publish(_ new: SessionState) {
        state = new
        for observer in observers.values { observer.yield(new) }
    }

    private func removeObserver(_ id: UUID) {
        observers[id] = nil
    }
}
