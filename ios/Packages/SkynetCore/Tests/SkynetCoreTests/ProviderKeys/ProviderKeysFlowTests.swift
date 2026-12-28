import Foundation
import Testing
@testable import SkynetCore

private let list = "GET /billing/byok/keys"
private let add = "POST /billing/byok/keys"
private let test = "POST /billing/byok/keys/k1/verify"
private let delete = "DELETE /billing/byok/keys/k1"

@MainActor @Suite struct ProviderKeysFlowTests {
    private let server = ProviderKeysServer()

    private func signIn() async throws -> (PhoneSession, ProviderKeysFlow) {
        let link = FakeServer()
        let session = PhoneSession(
            transport: link, store: FakeTokenStore(), install: FakeInstallMarker(isSet: true))
        try await session.begin(link.mintTokens())
        guard case .signedIn(let account) = try await session.start() else { throw SessionError.signedOut }
        return (session, ProviderKeysFlow(
            client: SignedInClient(account: account, session: session, transport: server)))
    }

    /// A flow that shows the saved keys.
    private func loaded(_ keys: [ProviderKeysServer.Saved] = [.init(id: "k1")]) async throws -> ProviderKeysFlow {
        await server.save(keys)
        let flow = try await signIn().1
        await flow.load()
        #expect(flow.state.keys?.map(\.id) == keys.map(\.id))
        return flow
    }

    @Test func theListShowsEachState() async throws {
        let flow = try await loaded([
            .init(id: "a"), .init(id: "b", status: "invalid"), .init(id: "c", status: "unverified"),
            .init(id: "d", status: "later"), .init(id: "e", provider: "custom", disabled: true),
        ])
        #expect(flow.state.keys?.map(\.state) == [.works, .failed, .notChecked, .notChecked, .off])
        #expect(flow.state.keys?.map(\.name) == ["OpenAI", "OpenAI", "OpenAI", "OpenAI", "custom"])
        #expect(flow.state.keys?.first?.last4 == "0001")
    }

    @Test func aFailedLoadKeepsTheKeys() async throws {
        let flow = try await loaded()
        await server.fail(list, .requestIsLost)
        await flow.load()
        #expect(flow.state.loadFailure == .offline)
        #expect(flow.state.keys?.count == 1)
        await flow.load()
        #expect(flow.state.loadFailure == nil)
    }

    @Test func aMoneyRefusalStatesAFact() async throws {
        let flow = try await loaded()
        await server.fail(add, .answer(402, #"{"code": "billing.insufficient_funds"}"#))
        #expect(await flow.add(providerKeysForm()) == false)
        #expect(flow.state.addFailure?.textKey == MoneyNotice.balanceTooLow.rawValue)
    }

    // MARK: Add

    @Test func aNewKeyComesAfterTheOthers() async throws {
        let flow = try await loaded()
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.keys?.count == 2)
        #expect(flow.state.keys?.first?.id == "k1")
        #expect(flow.state.notice == .added)
        #expect(!flow.state.isAdding)
        #expect(await server.count(add) == 1)
        #expect(await server.count(list) == 1)
    }

    @Test func anAddBeforeTheFirstListLoadsIt() async throws {
        let (_, flow) = try await signIn()
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.keys?.count == 1)
        #expect(flow.state.notice == .added)
    }

    @Test(arguments: [
        (400, "billing.byok_key_rejected", .rejected),
        (502, "billing.byok_key_unverifiable", .notChecked),
        (400, "billing.byok_too_many_keys", .tooMany),
        (503, "billing.byok_not_configured", .request(.server)),
        (504, nil, nil),
        (403, "auth.phone_route_not_allowed", .request(.server)),
        (422, nil, .request(.server)),
    ] as [(Int, String?, ProviderKeyFailure?)])
    func aRefusedKeyIsSentOnce(status: Int, code: String?, failure: ProviderKeyFailure?) async throws {
        let flow = try await loaded()
        let body = code.map { #"{"code": "\#($0)", "params": {"provider": "openai"}}"# } ?? "<html>"
        await server.fail(add, .answer(status, body))
        let closes = await flow.add(providerKeysForm())
        // Without a code, a 5xx answer does not say if the key was saved.
        #expect(closes == (failure == nil))
        #expect(flow.state.addFailure == failure)
        #expect(flow.state.notice == (failure == nil ? .addIsUnknown : nil))
        #expect(flow.state.keys?.count == 1)
        #expect(await server.count(add) == 1)
        flow.beginAdd()
        #expect(flow.state.addFailure == nil)
    }

    @Test func aLostAnswerShowsTheSavedKeyAndSendsNothingAgain() async throws {
        let flow = try await loaded()
        await server.fail(add, .answerIsLost)
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.notice == .added)
        #expect(flow.state.keys?.count == 2)
        #expect(await server.count(add) == 1)
        #expect(await server.count(list) == 2)
    }

    @Test func aLostRequestAsksThePerson() async throws {
        // This key has the same last characters, but it was there before.
        let flow = try await loaded()
        await server.fail(add, .requestIsLost)
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.notice == .addIsUnknown)
        #expect(await server.count(add) == 1)
    }

    @Test func aLostAddWithoutAListIsUnknown() async throws {
        let flow = try await loaded()
        await server.fail(add, .answerIsLost)
        await server.fail(list, .requestIsLost)
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.notice == .addIsUnknown)
        #expect(flow.state.loadFailure == .offline)
        await flow.load()
        #expect(flow.state.keys?.count == 2)
        #expect(await server.count(add) == 1)
    }

    /// The server saved the key, but the app cannot read the answer.
    @Test func anAddWithAnUnreadableAnswerLoadsTheList() async throws {
        let flow = try await loaded()
        await server.fail(add, .gateway(201))
        #expect(await flow.add(providerKeysForm()))
        #expect(flow.state.notice == .added)
        #expect(flow.state.addFailure == nil)
        #expect(flow.state.keys?.count == 2)
        #expect(await server.count(add) == 1)
    }

    @Test func aSecondTapSendsNothing() async throws {
        let flow = try await loaded()
        await server.hold(add)
        async let first = flow.add(providerKeysForm())
        await server.waitForHeld(1)
        #expect(flow.state.isAdding)
        #expect(await flow.add(providerKeysForm()) == false)
        await server.release(0)
        #expect(await first)
        #expect(await server.count(add) == 1)
    }

    @Test func aSignedOutPhoneSendsNoKey() async throws {
        let (session, flow) = try await signIn()
        try await session.signOut()
        #expect(await flow.add(providerKeysForm()) == false)
        #expect(await server.requests.isEmpty)
    }

    @Test func theKeyIsInNoStateAndNoError() async throws {
        let flow = try await loaded([])
        var texts: [String] = []
        flow.onChange = {
            var text = ""
            dump($0, to: &text)
            texts.append(text)
        }
        // The server repeats a wrong provider or id. The app keeps nothing of an error answer but its code.
        let echo = #"{"code": "billing.byok_key_rejected", "detail": "\#(providerKeysMarker)"}"#
        await server.fail(add, .answer(400, echo))
        _ = await flow.add(providerKeysForm())
        await server.fail(add, .answerIsLost)
        _ = await flow.add(providerKeysForm())
        _ = await flow.add(providerKeysForm())
        dump(flow, to: &texts[0])
        #expect(texts.count > 5)
        for text in texts { #expect(!text.contains(providerKeysMarker)) }
    }

    // MARK: Test and delete

    @Test(arguments: [
        ("verified", .works, .works),
        ("invalid", .failed, .failed(.rejected)),
        ("unverified", .notChecked, .failed(.notChecked)),
    ] as [(String, ProviderKey.State, ProviderKeyNotice)])
    func aTestShowsTheVerdict(verdict: String, state: ProviderKey.State, notice: ProviderKeyNotice) async throws {
        let flow = try await loaded([.init(id: "k1", status: "unverified")])
        await server.set(verdict: verdict)
        await flow.test("k1")
        #expect(flow.state.keys?.map(\.state) == [state])
        #expect(flow.state.notice == notice)
        #expect(flow.state.busy.isEmpty)
        flow.closeNotice()
        #expect(flow.state.notice == nil)
    }

    @Test func aTestOfADeletedKeyRemovesTheRow() async throws {
        let flow = try await loaded()
        await server.save([])
        await flow.test("k1")
        #expect(flow.state.keys == [])
        #expect(flow.state.notice == .failed(.alreadyDeleted))
    }

    @Test func anUnreadableKeyIsAFailedKey() async throws {
        let flow = try await loaded()
        await server.fail(test, .answer(409, #"{"code": "billing.byok_key_undecryptable"}"#))
        await flow.test("k1")
        #expect(flow.state.keys?.map(\.state) == [.failed])
        #expect(flow.state.notice == .failed(.unreadable))
    }

    @Test func aDeletedKeyLeavesTheList() async throws {
        let flow = try await loaded([.init(id: "k1"), .init(id: "k2")])
        await flow.delete("k1")
        #expect(flow.state.keys?.map(\.id) == ["k2"])
        #expect(flow.state.notice == nil)
        #expect(await server.saved.map(\.id) == ["k2"])
    }

    @Test func aLostDeletionShowsWhatTheServerDid() async throws {
        let flow = try await loaded()
        await server.fail(delete, .requestIsLost)
        await flow.delete("k1")
        #expect(flow.state.keys?.count == 1)
        #expect(flow.state.notice == .failed(.request(.offline)))
        await server.fail(delete, .answerIsLost)
        await flow.delete("k1")
        #expect(flow.state.keys == [])
        #expect(flow.state.notice == nil)
    }

    @Test(arguments: [500, 502, 504]) func aGatewayErrorAfterADeletionShowsTheNewList(status: Int) async throws {
        let flow = try await loaded()
        await server.fail(delete, .gateway(status))
        await flow.delete("k1")
        #expect(flow.state.keys == [])
        #expect(flow.state.notice == nil)
        #expect(await server.count(delete) == 1)
    }

    @Test func aGatewayErrorAfterATestShowsTheNewList() async throws {
        let flow = try await loaded()
        await server.set(verdict: "invalid")
        await server.fail(test, .gateway(504))
        await flow.test("k1")
        #expect(flow.state.keys?.map(\.state) == [.failed])
        // The verdict in the list can be from an earlier test, so the notice does not claim this one.
        #expect(flow.state.notice == .failed(.request(.server)))
        #expect(await server.count(test) == 1)
    }

    /// Without a new list, nobody knows what the server did.
    @Test func aGatewayErrorWithoutANewListKeepsTheKey() async throws {
        let flow = try await loaded()
        await server.fail(delete, .gateway(502))
        await server.fail(list, .requestIsLost)
        await flow.delete("k1")
        #expect(flow.state.keys?.count == 1)
        #expect(flow.state.notice == .failed(.request(.server)))
        #expect(flow.state.loadFailure == .offline)
    }

    @Test func aRefusalWithACodeNeedsNoNewList() async throws {
        let flow = try await loaded()
        await server.fail(test, .answer(503, #"{"code": "billing.byok_not_configured"}"#))
        await flow.test("k1")
        #expect(flow.state.notice == .failed(.request(.server)))
        #expect(await server.count(list) == 1)
    }

    @Test func aRefusedDeletionKeepsTheKey() async throws {
        let flow = try await loaded()
        await server.fail(delete, .answer(500, "<html>"))
        await flow.delete("k1")
        #expect(flow.state.keys?.count == 1)
        #expect(flow.state.notice == .failed(.request(.server)))
    }

    // MARK: Late answers

    @Test func anOlderListDoesNotReplaceANewerOne() async throws {
        let flow = try await loaded()
        await server.hold(list)
        async let old: Void = flow.load()
        await server.waitForHeld(1)
        await server.save([.init(id: "k2")])
        async let new: Void = flow.load()
        await server.waitForHeld(2)
        await server.release(1)
        await new
        #expect(flow.state.keys?.map(\.id) == ["k2"])
        await server.release(0)
        await old
        #expect(flow.state.keys?.map(\.id) == ["k2"])
    }

    @Test func aListFromBeforeADeletionDoesNotBringTheKeyBack() async throws {
        let flow = try await loaded([.init(id: "k1"), .init(id: "k2")])
        await server.hold(list)
        async let old: Void = flow.load()
        await server.waitForHeld(1)
        await server.stopHolding()
        await flow.delete("k1")
        await server.release(0)
        await old
        #expect(flow.state.keys?.map(\.id) == ["k2"])
        // The late list made room for a new one.
        #expect(await server.count(list) == 3)
    }

    @Test func aLateTestDoesNotBringADeletedKeyBack() async throws {
        let flow = try await loaded()
        await server.hold(test)
        async let testing: Void = flow.test("k1")
        await server.waitForHeld(1)
        #expect(flow.state.busy == ["k1"])
        // Another client deletes the key, and the list shows it.
        await server.save([])
        await flow.load()
        #expect(flow.state.keys == [])
        await server.release(0)
        await testing
        #expect(flow.state.keys == [])
    }

    @Test func aLateNoticeDoesNotReplaceANewerOne() async throws {
        let flow = try await loaded([.init(id: "k1"), .init(id: "k2")])
        await server.hold(test)
        async let first: Void = flow.test("k1")
        await server.waitForHeld(1)
        await server.set(verdict: "invalid")
        await flow.test("k2")
        #expect(flow.state.notice == .failed(.rejected))
        await server.release(0)
        await first
        #expect(flow.state.notice == .failed(.rejected))
        #expect(flow.state.keys?.map(\.state) == [.works, .failed])
    }

    @Test func eachTextIsInTheEnglishCatalog() throws {
        var root = URL(filePath: #filePath)
        for _ in 0..<7 { root.deleteLastPathComponent() }
        let texts = try JSONDecoder().decode(
            [String: String].self, from: Data(contentsOf: root.appending(path: "i18n/locales/ui/en.json")))
        let failures: [ProviderKeyFailure] = [
            .rejected, .notChecked, .tooMany, .alreadyDeleted, .unreadable, .request(.offline), .request(.server),
        ]
        let notices = [.added, .works, .addIsUnknown] + failures.map(ProviderKeyNotice.failed)
        for notice in notices { #expect(texts[notice.textKey] != nil, "\(notice.textKey)") }
    }
}
