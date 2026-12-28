import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct PushModelTests {
    private let store = AppNotificationStore(suiteName: "PushModelTests.\(UUID().uuidString)")

    @Test func theStoreKeepsItsValues() {
        #expect(!store.declined)
        #expect(store.deviceOwner == nil)
        store.declined = true
        store.deviceOwner = "ann"
        #expect(store.declined)
        #expect(store.deviceOwner == "ann")
        store.deviceOwner = nil
        #expect(store.deviceOwner == nil)
    }

    @Test func notNowClosesTheSentenceForGood() async {
        let prompt = PushPromptModel(permission: stubPushPermission(.notDetermined, store: store))
        #expect(!prompt.isShown)
        await prompt.reached(.chatTurnStarted) { true }
        #expect(prompt.isShown)
        await prompt.answer(accepted: false)
        // SwiftUI also reports that the sheet closed.
        await prompt.closed()
        await prompt.reached(.activeRunOpened) { true }
        #expect(!prompt.isShown)
    }

    @Test func aSentenceWithoutAnAnswerCanComeAgain() async {
        let prompt = PushPromptModel(permission: stubPushPermission(.notDetermined, store: store))
        await prompt.reached(.chatTurnStarted) { true }
        await prompt.closed()
        #expect(!prompt.isShown)
        await prompt.reached(.activeRunOpened) { true }
        #expect(prompt.isShown)
    }

    /// iOS lets the app ask one time only.
    @Test func nobodyIsAskedWhileTheServerCannotSend() async {
        let prompt = PushPromptModel(permission: stubPushPermission(.notDetermined, store: store))
        await prompt.reached(.chatTurnStarted) { false }
        #expect(!prompt.isShown)
        await prompt.reached(.chatTurnStarted) { true }
        #expect(prompt.isShown)
    }

    @Test func settingsLoadAfterARefusal() async {
        let grid = #"{"grid": {"finished": {"ios": true}, "product_news": {"ios": true}}, "ios_configured": true}"#
        let model = PushSettingsModel(
            preferences: PushPreferences(
                account: stubNotificationAccount,
                transport: StubNotificationTransport(answers: ["GET /account/notification-preferences": grid])),
            permission: stubPushPermission(.denied, store: store))
        await model.load()
        #expect(model.permission == .openSettings)
        #expect(model.isAvailable)
        #expect(model.status == .ready)
        #expect(model.rows == [.init(eventType: "finished", isOn: true)])
        // The change has no answer, so the switch goes back.
        await model.set(model.rows[0], isOn: false)
        #expect(model.saveFailed)
        #expect(model.rows == [.init(eventType: "finished", isOn: true)])
    }

    @Test func settingsShowALoadFailure() async {
        let model = PushSettingsModel(
            preferences: PushPreferences(account: stubNotificationAccount, transport: StubNotificationTransport()),
            permission: stubPushPermission(.notDetermined, store: store))
        await model.load()
        #expect(model.status == .failed)
        #expect(model.permission == .canTurnOn)
        await model.retry()
        #expect(model.status == .failed)
    }
}
