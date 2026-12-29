import Foundation
import Testing
@testable import SkynetCore

@Suite struct SignedInClientTests {
    private let server = FakeServer()
    private let store = FakeTokenStore()

    private func signIn() async throws -> (PhoneSession, SignedInClient) {
        let session = PhoneSession(transport: server, store: store, install: FakeInstallMarker(isSet: true))
        try await session.begin(server.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        return (session, SignedInClient(account: account, session: session, transport: server))
    }

    @Test func aCallHasTheToken() async throws {
        let (_, client) = try await signIn()
        #expect(try await client.send(.wallet).status == 200)
        #expect(await server.requests.last?.headers["Authorization"] == "Bearer access-1")
    }

    @Test func aDownloadHasNoToken() async throws {
        let (_, client) = try await signIn()
        _ = try? await client.download("https://files.example.com/export")
        #expect(
            await server.requests.last
                == SessionRequest(method: "GET", path: "https://files.example.com/export", timeout: 300))
    }

    @Test func aRefusedTokenIsRenewedOnceAndTheCallRepeats() async throws {
        let (_, client) = try await signIn()
        await server.forgetAccessToken()
        #expect(try await client.send(.wallet).status == 200)
        #expect(await server.count("/billing/wallet") == 2)
        #expect(await server.count("/desktop/link/token") == 1)
    }

    @Test func aTokenThatStaysRefusedGivesTheAnswerAndNoLoop() async throws {
        let (_, client) = try await signIn()
        await server.beforeAnswer { [server] _ in await server.forgetAccessToken() }
        await server.forgetAccessToken()
        #expect(try await client.send(.wallet).status == 401)
        #expect(await server.count("/billing/wallet") == 2)
    }

    @Test(arguments: [503, 429]) func aRefusedRefreshIsNotAMissingNetwork(status: Int) async throws {
        let (_, client) = try await signIn()
        await server.forgetAccessToken()
        await server.fail("/desktop/link/token", .answer(status, "{}"))
        do {
            _ = try await client.send(.wallet)
            Issue.record("The refresh was refused")
        } catch {
            #expect(RequestFailure(thrown: error) == .server)
        }
    }

    @Test func aRevokedLinkEndsTheSession() async throws {
        let (session, client) = try await signIn()
        await server.revokeLink()
        await #expect(throws: SessionError.signedOut) { try await client.send(.wallet) }
        #expect(try await session.start() == .signedOut(.revoked))
        #expect(await server.count("/desktop/link/token") == 0)
    }

    @Test func aClientOfAnEarlierSignInSendsNothing() async throws {
        let (session, client) = try await signIn()
        try await session.signOut()
        try await session.begin(server.mintTokens())
        await #expect(throws: SessionError.signedOut) { try await client.send(.wallet) }
        #expect(await server.count("/billing/wallet") == 0)
    }

    @Test func anotherUnauthorizedAnswerIsNotAboutTheToken() async throws {
        let (_, client) = try await signIn()
        await server.fail("/billing/wallet", .answer(401, #"{"code": "accounts.invalid_second_factor"}"#))
        #expect(try await client.send(.wallet).status == 401)
        #expect(await server.count("/desktop/link/token") == 0)
    }

    @Test(arguments: [
        (402, #"{"code": "billing.insufficient_funds"}"#, .money(.balanceTooLow)),
        (500, "<html>", .server),
        (404, #"{"code": "optimization.not_found"}"#, .server),
    ] as [(Int, String, RequestFailure)])
    func anErrorAnswerHasAFailureWithoutServerText(status: Int, body: String, failure: RequestFailure) {
        #expect(RequestFailure(SessionResponse(status: status, body: Data(body.utf8))) == failure)
    }

    @Test func aThrownErrorHasAFailure() {
        #expect(RequestFailure(thrown: URLError(.timedOut)) == .offline)
        #expect(RequestFailure(thrown: RequestFailure.server) == .server)
        #expect(RequestFailure(thrown: SessionError.server(status: 503, code: nil)) == .server)
        #expect(RequestFailure(thrown: StoreLocked()) == .server)
        #expect(throws: DecodingError.self) { try JSONDecoder().decode(BalanceState.self, from: Data("{}".utf8)) }
    }

    @Test func aRequestStaysOnTheHostOfTheApp() throws {
        let host = URL(string: "https://api.example.com")!
        let request = SessionRequest(
            method: "POST", path: "/a%20b?c=d%2Be", body: Data("{}".utf8),
            headers: ["Idempotency-Key": "1"], timeout: 9)
        let result = try URLSessionTransport.urlRequest(request, baseURL: host)
        #expect(result.url?.absoluteString == "https://api.example.com/a%20b?c=d%2Be")
        #expect(result.httpMethod == "POST")
        #expect(result.timeoutInterval == 9)
        #expect(result.value(forHTTPHeaderField: "Content-Type") == "application/json")
        #expect(result.value(forHTTPHeaderField: "Idempotency-Key") == "1")
        for path in ["@evil.example/a", ".evil.example/a", ":1@evil.example/", ""] {
            #expect(throws: (any Error).self) {
                try URLSessionTransport.urlRequest(SessionRequest(method: "GET", path: path), baseURL: host)
            }
        }
    }

    @Test func onlyACallWithoutATokenGoesToAnotherHost() throws {
        let host = URL(string: "https://api.example.com")!
        let link = "https://files.example.com/export?signature=a%2Fb"
        let result = try URLSessionTransport.urlRequest(SessionRequest(method: "GET", path: link), baseURL: host)
        #expect(result.url?.absoluteString == link)
        #expect(result.allHTTPHeaderFields?.isEmpty != false)
        for request in [
            SessionRequest(method: "GET", path: link, headers: ["Authorization": "Bearer token"]),
            SessionRequest(method: "POST", path: link),
            SessionRequest(method: "GET", path: link, body: Data()),
            SessionRequest(method: "GET", path: "http://files.example.com/export"),
            SessionRequest(method: "GET", path: "file:///etc/hosts"),
        ] {
            #expect(throws: (any Error).self) { try URLSessionTransport.urlRequest(request, baseURL: host) }
        }
    }
}
