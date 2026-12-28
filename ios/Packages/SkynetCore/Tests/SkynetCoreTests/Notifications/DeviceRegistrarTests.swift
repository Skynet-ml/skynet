import Foundation
import Testing

@testable import SkynetCore

private let put = "PUT /notifications/push/devices"
private let delete = "DELETE /notifications/push/devices"

@Suite(.timeLimit(.minutes(1))) struct DeviceRegistrarTests {
    let server = NotificationFakeServer()
    let system = NotificationFakeSystem(.allowed)
    let store = NotificationFakeStore()
    let registrar: DeviceRegistrar

    init() { registrar = makeNotificationRegistrar(server, system, store) }

    @Test(arguments: [("development", PushDevice.Environment.sandbox), ("production", .production)])
    func theSigningNamesThePushService(value: String, environment: PushDevice.Environment) {
        let profile = Data([0x30, 0x82, 0xFF])
            + Data("<dict>\n<key>aps-environment</key>\n\t\t<string>\(value)</string></dict>".utf8) + Data([0xFE, 0x00])
        #expect(PushDevice.Environment(profile: profile) == environment)
        #expect(PushDevice.Environment(profile: nil) == .production)
    }

    @Test func tokenIsLowercaseHex() {
        #expect(PushDevice.hex(Data([0x00, 0x0f, 0xa0, 0xff])) == "000fa0ff")
    }

    @Test func registersAfterSignInInEitherOrder() async throws {
        await registrar.tokenChanged("t1")
        await registrar.settled()
        #expect(await server.log == [])
        await registrar.signedIn(notificationAnn)
        await registrar.settled()
        #expect(await server.log == ["\(put) ann"])
        let body = try JSONSerialization.jsonObject(with: Data(await server.bodies[0].utf8)) as? [String: String]
        #expect(body == ["token": "t1", "environment": "sandbox", "locale": "en", "app_version": "1.0"])
        #expect(store.deviceOwner == "ann")
    }

    @Test func registersAgainOnlyForAChange() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.tokenChanged("t1")
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.count(put) == 1)
        await registrar.tokenChanged("t2")
        await registrar.settled()
        #expect(await server.devices == ["t2": notificationAnn])
    }

    @Test func aStartInAnotherLanguageRegistersAgain() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        let next = makeNotificationRegistrar(server, system, store, locale: "he")
        await next.signedIn(notificationAnn)
        await next.tokenChanged("t1")
        await next.settled()
        #expect(await server.bodies.last?.contains(#""locale":"he""#) == true)
        #expect(await server.devices == ["t1": notificationAnn])
    }

    @Test func aFailedSignOutRegistersAgain() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        system.setBadge(3)
        await #expect(throws: SessionError.signedOut) {
            try await registrar.signOut {
                #expect(store.deviceOwner == "ann")
                throw SessionError.signedOut
            }
        }
        // The person is still signed in, so nothing on the phone goes.
        #expect(system.cleared == 0)
        #expect(system.badges.last == 3)
        await registrar.settled()
        #expect(await server.devices == ["t1": notificationAnn])
        #expect(store.deviceOwner == "ann")
    }

    @Test func aDeletedAccountLeavesNothingOnThePhone() async {
        store.deviceOwner = "ann"
        await registrar.signedIn(notificationAnn)
        await registrar.sessionEnded(accountDeleted: true)
        #expect(store.deviceOwner == nil)
        #expect(system.cleared == 1)
        #expect(system.badges.last == 0)
    }

    /// The session ends on the phone before the server answers the revoke.
    @Test func aSlowRevokeDoesNotKeepTheOldNotifications() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut {
            #expect(system.cleared == 0)
            await registrar.sessionEnded()
            #expect(system.cleared == 1)
            #expect(system.badges.last == 0)
            #expect(store.deviceOwner == nil)
        }
        #expect(system.cleared == 1)
    }

    @Test(arguments: [notificationBen, SessionAccount(id: "link-2", email: "ann", name: "")])
    func aSignInDuringTheRevokeKeepsItsItems(next: SessionAccount) async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut {
            await registrar.sessionEnded()
            await registrar.signedIn(next)
            await registrar.settled()
            system.setBadge(3)
        }
        #expect(system.cleared == 1)
        #expect(system.badges.last == 3)
        #expect(store.deviceOwner == next.email)
        #expect(await server.devices == ["t1": next])
        // The end of this session is not a part of the old sign-out.
        await registrar.sessionEnded()
        #expect(system.cleared == 1)
        #expect(store.deviceOwner == next.email)
    }

    @Test func aChangeDuringARequestIsSentAfterIt() async {
        await server.hold(put)
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        await registrar.tokenChanged("t2")
        await registrar.tokenChanged("t3")
        #expect(await server.count(put) == 1)
        await server.release()
        await registrar.settled()
        #expect(await server.count(put) == 2)
        #expect(await server.devices == ["t3": notificationAnn])
    }

    @Test func aFailureIsRepeatedOnRefreshAndNotInALoop() async {
        await server.fail(put, 503)
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        #expect(await server.count(put) == 1)
        await server.fail(put, nil)
        await registrar.refresh()
        await registrar.settled()
        #expect(await server.devices == ["t1": notificationAnn])
    }

    @Test func signOutRemovesTheDeviceBeforeTheRevoke() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut { await server.revoke(notificationAnn) }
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
        await registrar.signedIn(notificationAnn)
        await registrar.signOut { await server.revoke(notificationAnn) }
        #expect(await server.log == ["\(delete) ann", "revoke ann"])
    }

    @Test func signOutStillRevokesWhenTheRemovalFails() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await server.fail(delete, 503)
        await registrar.signOut { await server.revoke(notificationAnn) }
        #expect(await server.log.last == "revoke ann")
        #expect(await server.devices == [:])
    }

    @Test func signOutWaitsForARegistrationInFlight() async {
        await server.hold(put)
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        async let out: Void = registrar.signOut { await server.revoke(notificationAnn) }
        for _ in 0..<50 { await Task.yield() }
        #expect(await server.log == ["\(put) ann"])
        await server.release()
        await out
        #expect(await server.log == ["\(put) ann", "\(delete) ann", "revoke ann"])
        #expect(await server.devices == [:])
    }

    @Test func aSecondAccountTakesThePhone() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.signOut { await server.revoke(notificationAnn) }
        await registrar.signedIn(notificationBen)
        await registrar.settled()
        #expect(await server.devices == ["t1": notificationBen])
        #expect(store.deviceOwner == "ben")
    }

    @Test func aLateAnswerDoesNotRegisterTheOldAccount() async {
        await server.hold(put)
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await server.waitFor(put)
        // The session of ann ends without a sign-out, and the old request still reaches the server.
        await registrar.sessionEnded()
        await registrar.signedIn(notificationBen)
        #expect(await server.count(put) == 1)
        await server.release()
        await registrar.settled()
        #expect(await server.log == ["\(put) ann", "\(put) ben"])
        #expect(await server.devices == ["t1": notificationBen])
        #expect(store.deviceOwner == "ben")
    }

    @Test func aNewSessionOfTheSamePersonRegistersAgain() async {
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        await registrar.sessionEnded()
        #expect(store.deviceOwner == "ann")
        #expect(system.cleared == 0)
        let again = SessionAccount(id: "link-2", email: "ann", name: "")
        await registrar.signedIn(again)
        await registrar.settled()
        #expect(await server.devices == ["t1": again])
        #expect(system.cleared == 0)
    }

    @Test func anotherAccountDoesNotKeepOldNotifications() async {
        store.deviceOwner = "ann"
        system.set(.denied)
        await registrar.signedIn(notificationBen)
        #expect(system.cleared == 1)
        #expect(store.deviceOwner == nil)
    }

    @Test func permissionOffInSettingsRemovesTheDevice() async {
        await registrar.signedIn(notificationAnn)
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
        #expect(await server.devices == ["t1": notificationAnn])
    }
}
