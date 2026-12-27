import Foundation
import Testing
@testable import SkynetCore

@Suite struct SignInFlowTests {
    private let server = FakeServer()
    private let store = FakeTokenStore()
    private let session: PhoneSession
    private let flow: SignInFlow

    init() {
        session = PhoneSession(transport: server, store: store, install: FakeInstallMarker(isSet: true))
        flow = SignInFlow(transport: server, session: session, client: testClient, challenge: fakeChallenge)
    }

    @Test func anEmailCodeSignsIn() async throws {
        let sent = await flow.submitEmail("  person@example.com\n")
        #expect(sent.step == .code)
        #expect(sent.email == "person@example.com")
        #expect(await flow.submitCode("123 456").step == .signedIn)
        let person = SessionAccount(id: "dl_1", email: "person@example.com", name: "Person")
        #expect(try await session.start() == .signedIn(person))
        #expect(store.session?.refreshToken == "refresh-2")
    }

    @Test func theVerifyRequestHasTheFieldsOfThePhoneContract() async throws {
        _ = await flow.submitEmail("person@example.com")
        _ = await flow.submitCode("123456")
        let verify = try #require(await server.bodies("/desktop/link/email/verify").first)
        #expect(
            Set(verify.keys) == [
                "email", "code", "code_challenge", "code_challenge_method", "scope", "device_name", "client_id",
                "redirect_uri",
            ])
        let exchange = try #require(await server.bodies("/desktop/link/token").first)
        #expect(Set(exchange.keys) == ["grant_type", "code", "code_verifier", "redirect_uri", "client_id"])
        #expect(exchange["grant_type"] == "authorization_code")
    }

    @Test func digitsOfOtherScriptsBecomeASCII() async {
        _ = await flow.submitEmail("person@example.com")
        #expect(await flow.submitCode("١٢٣٤٥٦").step == .signedIn)
    }

    @Test func aShortOrWrongCodeStaysOnTheCodeStep() async {
        _ = await flow.submitEmail("person@example.com")
        #expect(await flow.submitCode("123").failure == .invalidCode)
        #expect(await server.count("/desktop/link/email/verify") == 0)
        let wrong = await flow.submitCode("000000")
        #expect(wrong.step == .code)
        #expect(wrong.failure == .invalidCode)
        #expect(await flow.submitCode("123456").failure == nil)
    }

    @Test(arguments: [SecondFactor.authenticator("654 321"), .recovery(" recover-me ")])
    func anAccountWithASecondFactorNeedsIt(factor: SecondFactor) async {
        await server.set(totpCode: "654321")
        _ = await flow.submitEmail("person@example.com")
        let asked = await flow.submitCode("123456")
        #expect(asked.step == .secondFactor)
        #expect(asked.failure == nil)
        let wrong = await flow.submitSecondFactor(.authenticator("111111"))
        #expect(wrong.step == .secondFactor)
        #expect(wrong.failure == .invalidSecondFactor)
        #expect(await flow.submitSecondFactor(.recovery(" ")).failure == .invalidSecondFactor)
        #expect(await flow.submitSecondFactor(factor).step == .signedIn)
    }

    @Test func anEmailCodeThatExpiresAtTheSecondFactorGoesBackToTheCodeStep() async {
        await server.set(totpCode: "654321")
        _ = await flow.submitEmail("person@example.com")
        _ = await flow.submitCode("123456")
        await server.fail("/desktop/link/email/verify", .answer(400, #"{"code": "desktop.invalid_code"}"#))
        let state = await flow.submitSecondFactor(.authenticator("654321"))
        #expect(state.step == .code)
        #expect(state.failure == .invalidCode)
    }

    @Test func aLostTokenAnswerAsksForANewCodeAndDoesNotRepeatTheLinkCode() async {
        _ = await flow.submitEmail("person@example.com")
        await server.fail("/desktop/link/token", .answerIsLost)
        let state = await flow.submitCode("123456")
        #expect(state.step == .email)
        #expect(state.email == "person@example.com")
        #expect(state.failure == .interrupted)
        #expect(await server.count("/desktop/link/token") == 1)
        #expect(store.isEmpty)
    }

    @Test func aSessionThatCannotBeSavedIsNotSignedIn() async throws {
        _ = await flow.submitEmail("person@example.com")
        store.allowSaves(0)
        #expect(await flow.submitCode("123456").failure == .interrupted)
        #expect(try await session.start() == .signedOut(nil))
    }

    @Test func noNetworkKeepsTheStep() async {
        await server.fail("/desktop/link/email/start", .requestIsLost)
        let state = await flow.submitEmail("person@example.com")
        #expect(state.step == .email)
        #expect(state.failure == .offline)
        #expect(await flow.resendCode().step == .code)
        await server.fail("/desktop/link/email/verify", .requestIsLost)
        let offline = await flow.submitCode("123456")
        #expect(offline.step == .code)
        #expect(offline.failure == .offline)
        #expect(await flow.changeEmail().step == .email)
    }

    @Test func aDoubleTapSendsTheCodeOnce() async {
        _ = await flow.submitEmail("person@example.com")
        async let first = flow.submitCode("123456")
        async let second = flow.submitCode("123456")
        _ = await (first, second)
        #expect(await server.count("/desktop/link/email/verify") == 1)
        #expect(await flow.state.step == .signedIn)
    }

    @Test(arguments: [
        ("accounts.invalid_email", .invalidEmail),
        ("rate_limit.exceeded", .tooManyRequests(retryAfter: 40)),
        ("desktop.email_unavailable", .emailUnavailable),
        ("accounts.email_send_failed", .emailUnavailable),
        ("accounts.signups_closed", .signUpsClosed),
        ("accounts.monthly_capacity_reached", .monthlyCapacityReached),
        ("something.new", .other),
    ] as [(String, SignInFailure)])
    func eachServerCodeHasAFailure(code: String, failure: SignInFailure) async {
        await server.fail(
            "/desktop/link/email/start", .answer(400, #"{"code": "\#(code)", "params": {"retry_after": 40}}"#))
        #expect(await flow.submitEmail("person@example.com").failure == failure)
    }

    @Test func theChallengeEncodingMatchesRFC7636() {
        // The octets and the text come from Appendix B of the RFC.
        let digest: [UInt8] = [
            19, 211, 30, 150, 26, 26, 216, 236, 47, 22, 177, 12, 76, 152, 46, 8, 118, 168, 120, 173, 109, 241, 68, 86,
            110, 225, 137, 74, 203, 112, 249, 195,
        ]
        #expect(PKCE.base64URL(Data(digest)) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        #if canImport(CryptoKit)
        #expect(
            PKCE.challenge(for: "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
                == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
        #endif
        #expect(PKCE.verifier().count == 43)
        #expect(PKCE.verifier() != PKCE.verifier())
    }
}
