import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct AppModelTests {
    @Test func aPersonSignsInAndStaysSignedInAfterARestart() async throws {
        let launch = Launch()
        #expect(launch.model.screen == .starting)
        try await launch.run {
            try await launch.signIn()
            #expect(launch.model.signedIn?.account.email == "person@example.com")
        }
        let next = Launch(server: launch.server, store: launch.store)
        try await next.run {
            await next.model.start()
            try await next.wait { next.model.screen == .tabs }
        }
    }

    @Test func aNewInstallStartsAtSignInAndClearsTheOldItem() async throws {
        let old = Launch()
        try await old.run { try await old.signIn() }
        let store = StubStore(data: old.store.saved, isSet: false)
        let next = Launch(store: store)
        try await next.run {
            await next.model.start()
            try await next.wait { next.model.screen == .signIn }
        }
        #expect(store.saved == nil)
        #expect(next.model.notice == nil)
    }

    @Test func aRevokedLinkGoesToSignInAndSaysWhy() async throws {
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
            await launch.model.signedIn?.balance.load()
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == .revoked)
            try await launch.signIn()
            #expect(launch.model.notice == nil)
        }
    }

    @Test func aPhoneRemovedWhileTheAppWasAwayGoesToSignInOnReturn() async throws {
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
            await launch.model.appBecameActive()
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == .revoked)
        }
    }

    @Test func aReturnLoadsTheBalanceAgainAndKeepsTheOldNumberMeanwhile() async throws {
        let path = "/billing/wallet"
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            let balance = launch.model.signedIn!.balance
            await balance.load()
            await launch.server.hold(path)
            let isBack = Task { await launch.model.appBecameActive() }
            await launch.server.waitForHeld(path, 1)
            #expect(balance.state == .available(Decimal(1234) / 100))
            #expect(balance.failure == nil)
            await launch.server.answer(path, call: 0, (200, #"{"balance_cents": 500}"#))
            await isBack.value
            #expect(balance.state == .available(5))
        }
    }

    @Test func theFirstStartReadsTheSessionAndLeavesTheBalanceToTheTabs() async throws {
        let first = Launch()
        try await first.run { try await first.signIn() }
        let next = Launch(server: first.server, store: first.store)
        try await next.run {
            await next.model.appBecameActive()
            try await next.wait { next.model.screen == .tabs }
            #expect(await !next.server.paths.contains("/billing/wallet"))
            #expect(await next.server.paths.contains("/mobile/config"))
        }
    }

    @Test func signOutGoesToSignIn() async throws {
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            #expect(await launch.model.signOut())
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == nil)
            #expect(await launch.server.paths.last == "/desktop/link/revoke")
        }
    }

    @Test(arguments: [true, false]) func onlyAWantedSignOutClearsTheRunSetupsOnThePhone(isWanted: Bool) async throws {
        let launch = Launch()
        // The other tests share the saved values of the app, so this person is only here.
        let email = "setup-\(isWanted)@example.com"
        await launch.server.set(
            "/desktop/link/token", 200,
            #"{"access_token": "a", "expires_in": 3600, "refresh_token": "r", "link_id": "dl_1", "#
                + #""account": {"email": "\#(email)", "name": "Person"}}"#)
        let setups = RunSetupStore(account: email)
        defer { setups.removeAll() }
        try await launch.run {
            try await launch.signIn()
            setups.recent = [RunSetupPick(repository: "octo/parser", branch: "main")]
            if isWanted {
                #expect(await launch.model.signOut())
            } else {
                await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
                await launch.model.signedIn?.balance.load()
            }
            try await launch.wait { launch.model.screen == .signIn }
            #expect(setups.recent.isEmpty == isWanted)
        }
    }

    @Test func signOutWithoutTheServerSaysThatTheLinkCanStay() async throws {
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            await launch.server.drop("/desktop/link/revoke")
            #expect(await launch.model.signOut())
            try await launch.wait { launch.model.screen == .signIn }
            #expect(launch.model.notice == .linkNotRevoked)
        }
    }

    @Test func aSignOutThatCannotDeleteTheSessionKeepsTheTabs() async throws {
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            launch.store.isLocked = true
            #expect(await !launch.model.signOut())
            #expect(launch.model.screen == .tabs)
        }
    }

    @Test func aLockedPhoneCanTryAgain() async throws {
        let launch = Launch()
        launch.store.isLocked = true
        try await launch.run {
            await launch.model.start()
            #expect(launch.model.screen == .startFailed)
            launch.store.isLocked = false
            await launch.model.start()
            try await launch.wait { launch.model.screen == .signIn }
        }
    }

    @Test func anOldVersionSeesOnlyTheUpdateScreen() async throws {
        let launch = Launch(version: "1.9.0")
        await launch.server.set("/mobile/config", 200, #"{"minimum_version": "1.10.0"}"#)
        try await launch.run {
            try await launch.signIn()
            await launch.model.checkVersion()
            #expect(launch.model.screen == .updateRequired)
        }
    }

    @Test(arguments: [(200, #"{"minimum_version": null}"#), nil] as [(Int, String)?])
    func anOlderVersionAnswerDoesNotReplaceANewerOne(older: (Int, String)?) async throws {
        let path = "/mobile/config"
        let launch = Launch()
        await launch.server.hold(path)
        let first = Task { await launch.model.checkVersion() }
        await launch.server.waitForHeld(path, 1)
        let second = Task { await launch.model.checkVersion() }
        await launch.server.waitForHeld(path, 2)
        await launch.server.answer(path, call: 1, (200, #"{"minimum_version": "2.0.0"}"#))
        await second.value
        await launch.server.answer(path, call: 0, older)
        await first.value
        #expect(launch.model.screen == .updateRequired)
    }

    @Test func aFailedCheckKeepsTheLastAnswer() async throws {
        let launch = Launch()
        await launch.server.set("/mobile/config", 200, #"{"minimum_version": "2.0.0"}"#)
        await launch.model.checkVersion()
        await launch.server.drop("/mobile/config")
        await launch.model.checkVersion()
        #expect(launch.model.screen == .updateRequired)
        await launch.server.set("/mobile/config", 200, #"{"minimum_version": null}"#)
        await launch.model.checkVersion()
        #expect(launch.model.screen == .starting)
    }

    @Test func aLateSignOutAnswerSaysNothingAboutANewerSession() async throws {
        let path = "/desktop/link/revoke"
        let launch = Launch()
        try await launch.run {
            try await launch.signIn()
            await launch.server.hold(path)
            let signOut = Task { await launch.model.signOut() }
            await launch.server.waitForHeld(path, 1)
            try await launch.signIn()
            await launch.server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
            await launch.model.signedIn?.balance.load()
            try await launch.wait { launch.model.screen == .signIn }
            await launch.server.answer(path, call: 0, nil)
            #expect(await signOut.value)
            #expect(launch.model.notice == .revoked)
        }
    }

    @Test func aFailedVersionCheckDoesNotBlock() async throws {
        let launch = Launch()
        await launch.server.drop("/mobile/config")
        try await launch.run {
            await launch.model.checkVersion()
            try await launch.signIn()
        }
    }

    @Test func theOfflineBannerFollowsTheNetwork() async {
        let connectivity = Connectivity()
        await connectivity.follow(AsyncStream { $0.yield(false); $0.finish() })
        #expect(connectivity.isOffline)
        await connectivity.follow(AsyncStream { $0.yield(true); $0.finish() })
        #expect(!connectivity.isOffline)
    }
}
