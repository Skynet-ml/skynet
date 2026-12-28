import Testing

@testable import SkynetCore

@Suite(.timeLimit(.minutes(1))) struct PushPreferencesTests {
    let server = NotificationFakeServer()
    let preferences: PushPreferences

    init() { preferences = PushPreferences(account: notificationAnn, transport: server) }

    @Test func showsTheIPhoneColumnWithoutNews() async throws {
        await server.set(grid: [
            "finished": ["ios": true, "email": false], "failed": ["ios": false], "stuck": ["email": true],
            "product_news": ["inbox": true, "ios": true], "a_new_type": ["ios": true],
        ])
        try await preferences.load()
        #expect(await preferences.rows == [
            .init(eventType: "failed", isOn: false), .init(eventType: "finished", isOn: true),
        ])
    }

    /// Without a key of Apple the cells do nothing. An older server does not say it, and also sends nothing.
    @Test(arguments: [(true, true), (false, false), (nil, false)] as [(Bool?, Bool)])
    func theServerSaysIfItCanSend(isConfigured: Bool?, isAvailable: Bool) async throws {
        await server.set(grid: ["finished": ["ios": true]])
        await server.set(isConfigured: isConfigured)
        #expect(await !preferences.isAvailable)
        try await preferences.load()
        #expect(await preferences.isAvailable == isAvailable)
        await server.set(grid: [:])
        try await preferences.load()
        #expect(await !preferences.isAvailable)
    }

    @Test func changesOnlyTheIPhoneCell() async throws {
        await server.set(grid: ["finished": ["ios": true, "email": true]])
        try await preferences.load()
        try await preferences.set("finished", isOn: false)
        #expect(await server.bodies.last == #"{"grid":{"finished":{"ios":false}}}"#)
        #expect(await server.grid == ["finished": ["ios": false, "email": true]])
        #expect(await preferences.rows == [.init(eventType: "finished", isOn: false)])
    }

    @Test func newsNeverGetsAPush() async throws {
        await server.set(grid: ["product_news": ["inbox": true, "ios": false]])
        try await preferences.load()
        try await preferences.set("product_news", isOn: true)
        #expect(await server.count("PATCH") == 0)
    }

    @Test func aRefusedChangeGoesBack() async throws {
        await server.set(grid: ["finished": ["ios": true]])
        try await preferences.load()
        await server.hold("PATCH")
        await server.fail("PATCH", 503)
        let change = Task { try await preferences.set("finished", isOn: false) }
        await server.waitFor("PATCH")
        #expect(await preferences.rows == [.init(eventType: "finished", isOn: false)])
        await server.release()
        await #expect(throws: NotificationTransportError.status(503)) { try await change.value }
        #expect(await preferences.rows == [.init(eventType: "finished", isOn: true)])
    }

    @Test func theLastOfTwoQuickPressesWins() async throws {
        await server.set(grid: ["finished": ["ios": true]])
        try await preferences.load()
        await server.hold("PATCH")
        async let off: Void = preferences.set("finished", isOn: false)
        await server.waitFor("PATCH")
        async let on: Void = preferences.set("finished", isOn: true)
        await notificationEventually { await preferences.rows == [.init(eventType: "finished", isOn: true)] }
        await server.release()
        try await off
        try await on
        #expect(await preferences.rows == [.init(eventType: "finished", isOn: true)])
        #expect(await server.grid["finished"]?["ios"] == true)
    }
}
