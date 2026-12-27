import Foundation
import SkynetCore
@testable import Skynet

/// Answers the consent and report routes by method and path. The sign-in goes to `StubServer`.
actor ConsentServer: SessionTransport {
    static let read = "GET /ai-consent"
    static let accept = "PUT /ai-consent"
    static let withdraw = "DELETE /ai-consent"
    static let report = "POST /content-reports"

    private let signIn = StubServer()
    private var answers: [String: (Int, String)] = [:]
    private var isHeld: Set<String> = []
    private var held: [String: [CheckedContinuation<(Int, String)?, Never>]] = [:]
    /// The calls of these routes, each with its body.
    private(set) var calls: [String] = []
    private(set) var bodies: [Data] = []

    static func state(_ accepted: Bool, version: Int = AIConsentModel.textVersion) -> (Int, String) {
        (200, #"{"text_version": \#(version), "accepted": \#(accepted), "accepted_version": null}"#)
    }

    /// Without an answer, a call gets no answer.
    func set(_ call: String, _ answer: (Int, String)?) { answers[call] = answer }
    func hold(_ call: String) { isHeld.insert(call) }
    func waitForHeld(_ call: String, _ count: Int) async {
        while (held[call]?.count ?? 0) < count { await Task.yield() }
    }
    func answer(_ call: String, number: Int, _ answer: (Int, String)?) {
        held[call]?[number].resume(returning: answer)
    }

    func send(_ request: SessionRequest) async throws -> SessionResponse {
        guard ["/ai-consent", "/content-reports"].contains(request.path) else { return try await signIn.send(request) }
        let call = "\(request.method) \(request.path)"
        calls.append(call)
        bodies.append(request.body ?? Data())
        let answer: (Int, String)?
        if isHeld.contains(call) {
            answer = await withCheckedContinuation { held[call, default: []].append($0) }
        } else {
            answer = answers[call]
        }
        guard let (status, body) = answer else { throw URLError(.timedOut) }
        return SessionResponse(status: status, body: Data(body.utf8))
    }
}

extension SessionTransport {
    /// A client of a signed-in person.
    func signedInClient() async throws -> SignedInClient {
        let store = StubStore()
        let session = PhoneSession(transport: self, store: store, install: store)
        try await session.start()
        let flow = SignInFlow(
            transport: self, session: session,
            client: PhoneClient(redirectURI: "skynet-ios://link/callback", deviceName: "iPhone"))
        _ = await flow.submitEmail("person@example.com")
        _ = await flow.submitCode("123456")
        for await state in await session.states() {
            if case .signedIn(let account) = state {
                return SignedInClient(account: account, session: session, transport: self)
            }
        }
        throw URLError(.userAuthenticationRequired)
    }
}
