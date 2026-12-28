import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// The Runs feature on the session of the app: the account that signed out leaves nothing behind.
@MainActor @Suite struct RunsAccountTests {
    /// Signs in as the next person at each token request, and gives each token its own run.
    private actor Server: SessionTransport {
        private var people = 0

        func send(_ request: SessionRequest) async throws -> SessionResponse {
            switch request.path {
            case "/desktop/link/email/verify":
                return Self.answer(#"{"code":"link","expires_in":60}"#)
            case "/desktop/link/token":
                people += 1
                return Self.answer(
                    #"{"access_token":"\#(people)","expires_in":3600,"refresh_token":"r\#(people)","link_id":"l\#(people)","account":{"email":"p\#(people)@example.com","name":"P"}}"#
                )
            case let path where path.hasPrefix("/optimizations"):
                let person = request.headers["Authorization"]?.split(separator: " ").last ?? ""
                return Self.answer(
                    #"{"items":[{"optimization_id":"run-\#(person)","status":"success","username":"p\#(person)@example.com"}],"total":1}"#
                )
            default:
                return Self.answer("{}")
            }
        }

        private static func answer(_ json: String) -> SessionResponse {
            SessionResponse(status: 200, body: Data(json.utf8))
        }
    }

    private struct NoStreams: EventStreamConnection {
        func open(_ request: URLRequest) async throws -> EventStream { throw URLError(.notConnectedToInternet) }
    }

    private final class Memory: TokenStore, InstallMarker, @unchecked Sendable {
        private let lock = NSLock()
        private var data: Data?
        let isSet = true
        func set() {}
        func load() -> Data? { lock.withLock { data } }
        func save(_ data: Data) { lock.withLock { self.data = data } }
        func clear() { lock.withLock { data = nil } }
    }

    private let server = Server()

    private func signIn(_ session: PhoneSession) async throws -> RunListStore {
        let flow = SignInFlow(
            transport: server, session: session,
            client: PhoneClient(redirectURI: "skynet-ios-staging://link/callback", deviceName: "iPhone"))
        _ = await flow.submitEmail("p@example.com")
        _ = await flow.submitCode("123456")
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        let client = SignedInClient(account: account, session: session, transport: server)
        let connection = SignedInRunsConnection(
            client: client, streams: NoStreams(), baseURL: try #require(URL(string: "https://api.example.com")))
        return RunListStore(RunListModel(connection: connection, me: account.email))
    }

    @Test func theNextAccountSeesOnlyItsOwnRuns() async throws {
        let store = Memory()
        let session = PhoneSession(transport: server, store: store, install: store)
        let first = try await signIn(session)
        await first.model.refresh()
        #expect(first.state.runs.map(\.id) == ["run-1"])

        try await session.signOut()
        let second = try await signIn(session)
        #expect(second.state.runs.isEmpty)
        await second.model.refresh()
        #expect(second.state.runs.map(\.id) == ["run-2"])

        await first.model.refresh()
        #expect(first.state.runs.map(\.id) == ["run-1"])
        #expect(first.state.failure == .refused(status: 401, code: nil))
    }

    @Test func aRunOpensOneTimeAndOnlyForItsAccount() {
        let opener = RunOpener()
        let first = SessionAccount(id: "l1", email: "p@example.com", name: "P")
        let next = SessionAccount(id: "l2", email: "p@example.com", name: "P")
        opener.open("r1", for: first)
        #expect(opener.take(for: first) == "r1")
        #expect(opener.take(for: first) == nil)
        opener.open("r2", for: first)
        #expect(opener.take(for: next) == nil)
        #expect(opener.take(for: first) == nil)
    }
}
