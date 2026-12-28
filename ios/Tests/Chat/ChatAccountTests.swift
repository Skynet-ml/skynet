import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// The Chat feature on the session of the app: the account that signed out leaves nothing behind.
@MainActor @Suite struct ChatAccountTests {
    /// Signs in as the next person at each token request, and gives each token its own chat.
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
            case let path where path.hasPrefix("/agent/conversations"):
                let person = request.headers["Authorization"]?.split(separator: " ").last ?? ""
                return Self.answer(#"[{"id":"chat-\#(person)","title":"Chat \#(person)"}]"#)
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

    private func signIn(_ session: PhoneSession) async throws -> ChatListStore {
        let flow = SignInFlow(
            transport: server, session: session,
            client: PhoneClient(redirectURI: "skynet-ios-staging://link/callback", deviceName: "iPhone"))
        _ = await flow.submitEmail("p@example.com")
        _ = await flow.submitCode("123456")
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        let client = SignedInClient(account: account, session: session, transport: server)
        let host = try #require(URL(string: "https://api.example.com"))
        let connection = SignedInChatConnection(client: client, streams: NoStreams(), baseURL: host)
        return ChatListStore(ChatListModel(client: ChatHistoryClient(host: host, sender: connection)))
    }

    @Test func theNextAccountSeesOnlyItsOwnChats() async throws {
        let store = Memory()
        let session = PhoneSession(transport: server, store: store, install: store)
        let first = try await signIn(session)
        await first.model.refresh()
        #expect(first.state.chats.map(\.id) == ["chat-1"])

        try await session.signOut()
        let second = try await signIn(session)
        #expect(second.state.chats.isEmpty)
        await second.model.refresh()
        #expect(second.state.chats.map(\.id) == ["chat-2"])

        await first.model.refresh()
        #expect(first.state.chats.map(\.id) == ["chat-1"])
        #expect(first.state.failure == .refused(status: 401, code: nil))
    }

    @Test func aChatOpensOneTimeAndOnlyForItsAccount() {
        let opener = ChatOpener()
        let first = SessionAccount(id: "l1", email: "p@example.com", name: "P")
        let next = SessionAccount(id: "l2", email: "p@example.com", name: "P")
        opener.open("c1", for: first)
        #expect(opener.take(for: first) == "c1")
        #expect(opener.take(for: first) == nil)
        opener.open("c2", for: first)
        #expect(opener.take(for: next) == nil)
        #expect(opener.take(for: first) == nil)
    }
}
