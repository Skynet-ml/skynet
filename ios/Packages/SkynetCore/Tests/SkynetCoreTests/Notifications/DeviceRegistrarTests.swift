import Foundation
import Testing

@testable import SkynetCore

private let put = "PUT /notifications/push/devices"
private let delete = "DELETE /notifications/push/devices"

@Suite(.timeLimit(.minutes(1))) struct DeviceRegistrarTests {
    let server = FakeServer()
    let system = FakeSystem(.allowed)
    let store = FakeStore()
    let registrar: DeviceRegistrar

    init() { registrar = makeRegistrar(server, system, store) }

    @Test func tokenIsLowercaseHex() {
        #expect(PushDevice.hex(Data([0x00, 0x0f, 0xa0, 0xff])) == "000fa0ff")
    }

    @Test func registersAfterSignInInEitherOrder() async throws {
        await registrar.tokenChanged("t1")
        await registrar.settled()
        #expect(await server.log == [])
        await registrar.signedIn(ann)
        await registrar.settled()
        #expect(await server.log == ["\(put) ann"])
        let body = try JSONSerialization.jsonObject(with: Data(await server.bodies[0].utf8)) as? [String: String]
        #expect(body == ["token": "t1", "environment": "sandbox", "locale": "en", "app_version": "1.0"])
        #expect(store.deviceOwner == "ann")
    }

    @Test func registersAgainOnlyForAChange() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.tokenChanged("t1")
        await registrar.localeChanged("en")
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.count(put) == 1)
        await registrar.tokenChanged("t2")
        await registrar.settled()
        #expect(await server.devices == ["t2": ann])
        await registrar.localeChanged("he")
        await registrar.settled()
        #expect(await server.count(put) == 3)
        #expect(await server.bodies.last?.contains(#""locale":"he""#) == true)
    }

    @Test func aChangeDuringARequestIsSentAfterIt() async {
        await server.hold(put)
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        await registrar.tokenChanged("t2")
        await registrar.tokenChanged("t3")
        #expect(await server.count(put) == 1)
        await server.release()
        await registrar.settled()
        #expect(await server.count(put) == 2)
        #expect(await server.devices == ["t3": ann])
    }

    @Test func aFailureIsRepeatedOnRefreshAndNotInALoop() async {
        await server.fail(put, 503)
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        #expect(await server.count(put) == 1)
        await server.fail(put, nil)
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.devices == ["t1": ann])
    }

    @Test func signOutRemovesTheDeviceBeforeTheRevoke() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut { await server.revoke(ann) }
        #expect(await server.log == ["\(put) ann", "\(delete) ann", "revoke ann"])
        #expect(await server.timeouts.last == 5)
        #expect(await server.devices == [:])
        #expect(system.badges.last == 0)
        #expect(system.cleared == 1)
        #expect(store.deviceOwner == nil)
        await registrar.tokenChanged("t2")
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.count(put) == 1)
    }

    @Test func signOutRemovesADeviceFromAnEarlierStart() async {
        store.deviceOwner = "ann"
        await registrar.signedIn(ann)
        await registrar.signOut { await server.revoke(ann) }
        #expect(await server.log == ["\(delete) ann", "revoke ann"])
    }

    @Test func signOutStillRevokesWhenTheRemovalFails() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await server.fail(delete, 503)
        await registrar.signOut { await server.revoke(ann) }
        #expect(await server.log.last == "revoke ann")
        #expect(await server.devices == [:])
    }

    @Test func signOutWaitsForARegistrationInFlight() async {
        await server.hold(put)
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        async let out: Void = registrar.signOut { await server.revoke(ann) }
        for _ in 0..<50 { await Task.yield() }
        #expect(await server.log == ["\(put) ann"])
        await server.release()
        await out
        #expect(await server.log == ["\(put) ann", "\(delete) ann", "revoke ann"])
        #expect(await server.devices == [:])
    }

    @Test func aSecondAccountTakesThePhone() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut { await server.revoke(ann) }
        await registrar.signedIn(ben)
        await registrar.settled()
        #expect(await server.devices == ["t1": ben])
        #expect(store.deviceOwner == "ben")
    }

    @Test func aLateAnswerDoesNotRegisterTheOldAccount() async {
        await server.hold(put)
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        // The session of ann ends without a sign-out, and the old request still reaches the server.
        await registrar.sessionEnded()
        await registrar.signedIn(ben)
        #expect(await server.count(put) == 1)
        await server.release()
        await registrar.settled()
        #expect(await server.log == ["\(put) ann", "\(put) ben"])
        #expect(await server.devices == ["t1": ben])
        #expect(store.deviceOwner == "ben")
    }

    @Test func aNewSessionOfTheSamePersonRegistersAgain() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.sessionEnded()
        #expect(store.deviceOwner == "ann")
        #expect(system.cleared == 0)
        let again = NotificationAccount(username: "ann", sessionID: "link-2")
        await registrar.signedIn(again)
        await registrar.settled()
        #expect(await server.devices == ["t1": again])
        #expect(system.cleared == 0)
    }

    @Test func anotherAccountDoesNotKeepOldNotifications() async {
        store.deviceOwner = "ann"
        system.set(.denied)
        await registrar.signedIn(ben)
        #expect(system.cleared == 1)
        #expect(store.deviceOwner == nil)
    }

    @Test func permissionOffInSettingsRemovesTheDevice() async {
        await registrar.signedIn(ann)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        system.set(.denied)
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.devices == [:])
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.count(delete) == 1)
        system.set(.allowed)
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.devices == ["t1": ann])
    }
}
