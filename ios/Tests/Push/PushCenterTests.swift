import Foundation
import SkynetCore
import Testing
@testable import Skynet

extension Launch {
    /// A phone that allows notifications, with its own store.
    fileprivate init(
        server: StubServer, notifications store: AppNotificationStore, tokens: StubStore = StubStore(),
        status: PushAuthorization = .allowed
    ) {
        let session = PhoneSession(transport: server, store: tokens, install: tokens)
        let client = PhoneClient(redirectURI: "skynet-ios://link/callback", deviceName: "iPhone")
        self.server = server
        self.store = tokens
        model = AppModel(
            environment: AppEnvironment(
                transport: server,
                session: session,
                makeSignInFlow: { SignInFlow(transport: server, session: session, client: client) },
                appVersion: "1.0.0",
                notificationSystem: StubNotificationSystem(status: status),
                notificationStore: store
            )
        )
    }
}

/// The notifications on the session of the app, from the sign-in to each end of the session.
@MainActor @Suite(.serialized, .timeLimit(.minutes(1))) struct PushCenterTests {
    private static let preferences = "/account/notification-preferences"
    private static let devices = "/notifications/push/devices"
    private static let revoke = "/desktop/link/revoke"
    private static let chat = PushTarget.chat("c1")
    private static let run = PushTarget.run("r1")

    private let server = StubServer()
    private let store = AppNotificationStore(suiteName: "PushCenterTests.\(UUID().uuidString)")
    private let launch: Launch
    private var push: PushCenter { launch.model.push }

    init() { launch = Launch(server: server, notifications: store) }

    /// The device calls and the revoke, in their order.
    private func calls() async -> [String] {
        await server.paths.filter { [Self.devices, Self.revoke].contains($0) }
    }

    private func signInAndRegister() async throws {
        await server.set(Self.devices, 200, "{}")
        try await launch.signIn()
        push.tokenChanged(Data([0x0a]))
        while await calls().isEmpty { try await Task.sleep(for: .milliseconds(2)) }
    }

    @Test func aSignInRegistersAndASignOutRemovesTheDeviceFirst() async throws {
        try await launch.run {
            try await signInAndRegister()
            #expect(store.deviceOwner == "person@example.com")
            #expect(await launch.model.signOut())
            #expect(await calls() == [Self.devices, Self.devices, Self.revoke])
            try await launch.wait { launch.model.screen == .signIn }
            #expect(store.deviceOwner == nil)
        }
    }

    @Test func aFailedRemovalDoesNotStopTheSignOut() async throws {
        try await launch.run {
            try await signInAndRegister()
            await server.drop(Self.devices)
            #expect(await launch.model.signOut())
            #expect(await calls().last == Self.revoke)
            try await launch.wait { launch.model.screen == .signIn }
        }
    }

    @Test func aSecondTapOnSignOutWaitsForTheFirst() async throws {
        try await launch.run {
            try await signInAndRegister()
            await server.hold(Self.devices)
            let first = Task { await launch.model.signOut() }
            await server.waitForHeld(Self.devices, 1)
            #expect(await launch.model.signOut())
            #expect(await !calls().contains(Self.revoke))
            await server.answer(Self.devices, call: 0, (200, "{}"))
            #expect(await first.value)
            #expect(await calls().last == Self.revoke)
        }
    }

    @Test func aSignOutThatCannotDeleteTheSessionRegistersAgain() async throws {
        try await launch.run {
            try await signInAndRegister()
            launch.store.isLocked = true
            #expect(await !launch.model.signOut())
            while await calls().count < 3 { try await Task.sleep(for: .milliseconds(2)) }
            #expect(await calls() == [Self.devices, Self.devices, Self.devices])
            #expect(launch.model.screen == .tabs)
            launch.store.isLocked = false
            #expect(await launch.model.signOut())
        }
    }

    @Test func aTapWaitsForTheSignInOfTheSamePerson() async throws {
        try await launch.run {
            try await signInAndRegister()
            await server.set("/billing/wallet", 401, #"{"code": "desktop.link_revoked"}"#)
            await launch.model.signedIn?.balance.load()
            try await launch.wait { launch.model.screen == .signIn }
            push.tapped(Self.chat)
            #expect(ChatOpener.shared.request == nil)
            try await launch.signIn()
            try await launch.wait { launch.model.signedIn?.tab == .chat }
            #expect(ChatOpener.shared.take(for: try #require(launch.model.signedIn).account) == "c1")
        }
    }

    @Test func aTapThatStartsTheAppOpensItsChat() async throws {
        try await launch.run { try await signInAndRegister() }
        let next = Launch(server: server, notifications: store, tokens: launch.store)
        // iOS gives the tap before the app has read the saved session.
        next.model.push.tapped(Self.chat)
        try await next.run {
            await next.model.start()
            try await next.wait { next.model.signedIn?.tab == .chat }
            #expect(ChatOpener.shared.take(for: try #require(next.model.signedIn).account) == "c1")
        }
    }

    @Test func aTapForAnotherPersonOpensNothing() async throws {
        store.deviceOwner = "other@example.com"
        push.tapped(Self.chat)
        try await launch.run {
            try await signInAndRegister()
            #expect(launch.model.signedIn?.tab == .runs)
            #expect(ChatOpener.shared.request == nil)
            push.tapped(.inbox)
            #expect(launch.model.signedIn?.tab == .inbox)
            push.tapped(Self.run)
            #expect(launch.model.signedIn?.tab == .runs)
        }
    }

    /// Each tap closes the sheets, also when its screen is in the tab that is open already.
    @Test func eachTapClosesTheCovers() async throws {
        try await launch.run {
            try await signInAndRegister()
            let session = try #require(launch.model.signedIn)
            #expect(session.openedTargets == 0)
            push.tapped(Self.run)
            push.tapped(Self.run)
            #expect(session.openedTargets == 2)
            push.tapped(Self.chat)
            push.tapped(.inbox)
            #expect(session.openedTargets == 4)
            session.tab = .runs
            #expect(session.openedTargets == 4)
        }
    }

    // MARK: Chats on a computer

    private func computerChat() throws -> ComputerPushTarget {
        try #require(ComputerPushTarget(userInfo: ["path": "/computers/c9/chats/a", "signal": "needs_you"]))
    }

    /// This phone has no pairing with the computer, so the route says that and asks for no Face ID.
    @Test func aTapOnAComputerPushOpensTheChatTab() async throws {
        let target = try computerChat()
        try await launch.run {
            try await signInAndRegister()
            let session = try #require(launch.model.signedIn)
            push.tapped(target)
            #expect(session.tab == .chat)
            #expect(session.openedTargets == 1)
            try await launch.wait { session.computerPush.screen == .notPaired }
        }
    }

    @Test func aTapOnAComputerPushWaitsForTheSignIn() async throws {
        try await launch.run { try await signInAndRegister() }
        let next = Launch(server: server, notifications: store, tokens: launch.store)
        next.model.push.tapped(Self.run)
        next.model.push.tapped(try computerChat())
        try await next.run {
            await next.model.start()
            try await next.wait { next.model.signedIn?.computerPush.screen == .notPaired }
            // The last tap wins.
            #expect(next.model.signedIn?.openedTargets == 1)
            #expect(next.model.signedIn?.tab == .chat)
        }
    }

    @Test func aComputerPushOfAnotherPersonOpensAndShowsNothing() async throws {
        let target = try computerChat()
        #expect(!push.arrived(target))
        try await launch.run {
            try await signInAndRegister()
            #expect(push.arrived(target))
            store.deviceOwner = "other@example.com"
            #expect(!push.arrived(target))
            push.tapped(target)
            #expect(launch.model.signedIn?.openedTargets == 0)
            store.deviceOwner = nil
            push.tapped(target)
            #expect(launch.model.signedIn?.tab == .inbox)
        }
    }

    @Test func aDeletedAccountLeavesNoOwner() async throws {
        await server.set("/account/delete", 200, "{}")
        try await launch.run {
            try await signInAndRegister()
            let deletion = AccountDeletionModel(client: try #require(launch.model.signedIn).client)
            await deletion.sendCode()
            await deletion.submitCode("123456")
            try await launch.wait { launch.model.screen == .signIn && store.deviceOwner == nil }
            #expect(await calls() == [Self.devices])
        }
    }

    @Test func theScreenInFrontHasNoBanner() async throws {
        try await launch.run {
            try await signInAndRegister()
            #expect(push.arrived(Self.run))
            push.screenChanged(from: nil, to: Self.run)
            #expect(!push.arrived(Self.run))
            #expect(push.arrived(Self.chat))
            // The next screen appears before the last one goes.
            push.screenChanged(from: nil, to: Self.chat)
            push.screenChanged(from: Self.run, to: nil)
            #expect(!push.arrived(Self.chat))
            // SwiftUI can replace the content of one screen: the new part appears before the old one goes.
            push.screenChanged(from: nil, to: Self.chat)
            push.screenChanged(from: Self.chat, to: nil)
            #expect(!push.arrived(Self.chat))
            push.screenChanged(from: Self.chat, to: nil)
            #expect(push.arrived(Self.chat))
        }
    }

    @Test func aNewChatHasNoBannerAfterItGotItsID() async throws {
        try await launch.run {
            try await signInAndRegister()
            push.screenChanged(from: nil, to: nil)
            #expect(push.arrived(Self.chat))
            push.screenChanged(from: nil, to: Self.chat)
            #expect(!push.arrived(Self.chat))
            push.screenChanged(from: Self.chat, to: Self.run)
            #expect(push.arrived(Self.chat))
            #expect(!push.arrived(Self.run))
            push.screenChanged(from: Self.run, to: nil)
            #expect(push.arrived(Self.run))
        }
    }

    @Test func theFirstMessageOfANewChatAsksForNotifications() async throws {
        let launch = Launch(server: server, notifications: store, status: .notDetermined)
        await server.set(Self.preferences, 200, #"{"grid": {"finished": {"ios": true}}, "ios_configured": true}"#)
        try await launch.run {
            try await launch.signIn()
            let session = try #require(launch.model.signedIn)
            let pages = ChatPages(
                host: try #require(URL(string: "https://api.example.com")), connection: ChatFakeServer(),
                onTurnAccepted: { [weak session] in session?.chatTurnStarted() })
            let page = pages.newChat()
            page.composer.start()
            #expect(page.id == nil)
            #expect(!launch.model.push.prompt.isShown)
            page.composer.setText("Say hello")
            await page.composer.tap()
            #expect(page.id == "chat")
            try await launch.wait { launch.model.push.prompt.isShown }
            page.composer.stop()
        }
    }

    @Test func aLateAnswerAfterTheSignOutAsksNobody() async throws {
        let launch = Launch(server: server, notifications: store, status: .notDetermined)
        await server.set(Self.preferences, 200, #"{"grid": {"finished": {"ios": true}}, "ios_configured": true}"#)
        try await launch.run {
            try await launch.signIn()
            let session = try #require(launch.model.signedIn)
            #expect(await launch.model.signOut())
            try await launch.wait { launch.model.screen == .signIn }
            await launch.model.push.reached(.chatTurnStarted, in: session)
            #expect(!launch.model.push.prompt.isShown)
            try await launch.signIn()
            #expect(!launch.model.push.prompt.isShown)
        }
    }

    @Test func aServerWithoutAKeyAsksNobody() async throws {
        let launch = Launch(server: server, notifications: store, status: .notDetermined)
        await server.set(Self.preferences, 200, #"{"grid": {"finished": {"ios": true}}, "ios_configured": false}"#)
        try await launch.run {
            try await launch.signIn()
            let session = try #require(launch.model.signedIn)
            await launch.model.push.reached(.chatTurnStarted, in: session)
            #expect(!launch.model.push.prompt.isShown)
            #expect(session.pushSettings.status == .ready)
            #expect(!session.pushSettings.isAvailable)
            #expect(!store.declined)
        }
    }

    @Test func aMissingNetworkHasOneRetryForTheAccount() async throws {
        try await launch.run {
            try await launch.signIn()
            let session = try #require(launch.model.signedIn)
            await server.drop("/billing/wallet")
            await session.balance.load()
            await session.pushSettings.load()
            #expect(session.pushSettings.status == .failed)
            #expect(!session.settingsHaveOwnRetry)
            await server.set("/billing/wallet", 200, #"{"balance_cents": 1}"#)
            await server.set(Self.preferences, 200, #"{"grid": {}}"#)
            await session.retryBalance()
            #expect(session.balance.failure == nil)
            #expect(session.pushSettings.status == .ready)
        }
    }

    @Test func aFailureOfOnePartHasItsOwnRetry() async throws {
        try await launch.run {
            try await launch.signIn()
            let session = try #require(launch.model.signedIn)
            await server.set("/billing/wallet", 402, #"{"code": "billing.insufficient_funds"}"#)
            await server.set(Self.preferences, 404, "{}")
            await session.balance.load()
            await session.pushSettings.load()
            #expect(session.settingsHaveOwnRetry)
            let before = await server.paths.filter { $0 == Self.preferences }.count
            await session.retryBalance()
            #expect(await server.paths.filter { $0 == Self.preferences }.count == before)
        }
    }
}
