import Testing

@testable import SkynetCore

@Suite(.timeLimit(.minutes(1))) struct PushPermissionTests {
    let server = NotificationFakeServer()
    let store = NotificationFakeStore()

    func make(_ system: NotificationFakeSystem) -> (PushPermission, DeviceRegistrar) {
        let registrar = makeNotificationRegistrar(server, system, store)
        return (PushPermission(system: system, store: store, registrar: registrar), registrar)
    }

    @Test func startAndSignInDoNotAsk() async {
        let system = NotificationFakeSystem(.notDetermined)
        let (_, registrar) = make(system)
        await registrar.signedIn(notificationAnn)
        await registrar.refresh()
        await registrar.settled()
        #expect(system.prompts == 0)
        #expect(system.registrations == 0)
        #expect(await server.log == [])
    }

    @Test(arguments: [PushPermission.Moment.chatTurnStarted, .activeRunOpened])
    func asksAtTheMomentAndRegisters(moment: PushPermission.Moment) async {
        let system = NotificationFakeSystem(.notDetermined)
        let (permission, registrar) = make(system)
        await registrar.signedIn(notificationAnn)
        #expect(await permission.shouldExplain(at: moment))
        #expect(system.prompts == 0)
        await permission.answer(accepted: true)
        #expect(system.prompts == 1)
        #expect(system.registrations == 1)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        #expect(await server.devices == ["t1": notificationAnn])
        #expect(await permission.state() == .on)
        #expect(await !permission.shouldExplain(at: moment))
    }

    @Test func showsOneSentenceAtATime() async {
        let (permission, _) = make(NotificationFakeSystem(.notDetermined))
        #expect(await permission.shouldExplain(at: .chatTurnStarted))
        #expect(await !permission.shouldExplain(at: .activeRunOpened))
        await permission.dismissed()
        #expect(await permission.shouldExplain(at: .activeRunOpened))
    }

    @Test func neverAsksAgainAfterANoToTheSentence() async {
        let system = NotificationFakeSystem(.notDetermined)
        let (permission, _) = make(system)
        _ = await permission.shouldExplain(at: .chatTurnStarted)
        await permission.answer(accepted: false)
        let (afterRestart, _) = make(system)
        #expect(await !afterRestart.shouldExplain(at: .activeRunOpened))
        #expect(system.prompts == 0)
        #expect(await afterRestart.state() == .canTurnOn)
        await afterRestart.turnOn()
        #expect(system.prompts == 1)
    }

    @Test func neverAsksAgainAfterASystemRefusal() async {
        let system = NotificationFakeSystem(.notDetermined, grants: false)
        let (permission, registrar) = make(system)
        await registrar.signedIn(notificationAnn)
        _ = await permission.shouldExplain(at: .chatTurnStarted)
        await permission.answer(accepted: true)
        #expect(await !permission.shouldExplain(at: .chatTurnStarted))
        #expect(await permission.state() == .openSettings)
        await permission.turnOn()
        #expect(system.prompts == 1)
        #expect(system.registrations == 0)
    }

    @Test func inboxAndPreferencesWorkAfterARefusal() async throws {
        let system = NotificationFakeSystem(.denied)
        let (_, registrar) = make(system)
        await server.set(items: [.init(id: "1", link: "/chat?chat=c")])
        await server.set(grid: ["finished": ["ios": true]])
        await registrar.signedIn(notificationAnn)
        await registrar.tokenChanged("t1")
        await registrar.settled()
        let inbox = Inbox(account: notificationAnn, transport: server, system: system)
        await inbox.refresh()
        #expect(await inbox.open(inbox.snapshot.items[0]) == .chat("c"))
        #expect(await inbox.snapshot.unread == 0)
        let preferences = PushPreferences(account: notificationAnn, transport: server)
        try await preferences.load()
        try await preferences.set("finished", isOn: false)
        #expect(await preferences.rows == [.init(eventType: "finished", isOn: false)])
        #expect(await server.count("PUT") == 0)
    }
}
