import Foundation
import Testing

@testable import SkynetCore

/// Ids that sort as time does: "09" is the newest of nine.
private func items(_ count: Int) -> [NotificationFakeServer.Item] {
    (1...count).reversed().map { .init(id: String(format: "%02d", $0)) }
}

@Suite(.timeLimit(.minutes(1))) struct InboxTests {
    let server = NotificationFakeServer()
    let system = NotificationFakeSystem(.allowed)
    let inbox: Inbox

    init() { inbox = Inbox(account: notificationAnn, transport: server, system: system) }

    func ids() async -> [String] { await inbox.snapshot.items.map(\.id) }

    @Test func decodesAnItem() throws {
        let page = try JSONDecoder().decode(
            NotificationPage.self,
            from: Data(
                """
                {"items": [{"id": "n", "event_type": "a_new_type", "optimization_id": null, "title": "T",
                  "facts": {"score": 1, "delta": -0.5, "no_score": true, "stop_cause": "x", "detail": 7},
                  "link": "/optimizations/r", "focused": true, "urgent": true,
                  "created_at": "2026-01-02T03:04:05.123456+00:00", "read_at": null}], "next_cursor": null}
                """.utf8))
        let item = page.items[0]
        #expect(item.eventType == "a_new_type")
        #expect(item.target == .run("r"))
        #expect(item.facts.score == 1 && item.facts.delta == -0.5 && item.facts.noScore)
        #expect(item.facts.detail == nil)
        #expect(abs(item.createdAt.timeIntervalSince1970 - 1_767_323_045.123456) < 0.000001)
        #expect(item.isUnread)
    }

    @Test func pagesWithoutRepeats() async {
        await server.set(items: items(7))
        await inbox.refresh()
        #expect(await ids() == ["07", "06", "05"])
        await server.add(.init(id: "08"))
        await inbox.loadMore()
        await inbox.refresh()
        #expect(await ids() == ["08", "07", "06", "05", "04", "03", "02"])
        await inbox.loadMore()
        #expect(await ids() == ["08", "07", "06", "05", "04", "03", "02", "01"])
        #expect(await !inbox.snapshot.hasMore)
        await inbox.loadMore()
        #expect(await server.count("GET /notifications ann") == 4)
    }

    @Test func twoLoadsAtOnceReadOnePage() async {
        await server.set(items: items(7))
        await inbox.refresh()
        async let first: Void = inbox.loadMore()
        async let second: Void = inbox.loadMore()
        _ = await (first, second)
        #expect(await ids() == ["07", "06", "05", "04", "03", "02"])
    }

    @Test func aFailedOlderPageIsNotLoadedAgainByItself() async {
        let older = "GET /notifications ann"
        await server.set(items: items(7))
        await inbox.refresh()
        await server.fail("GET", 503)
        for _ in 0..<50 { await inbox.loadMore(automatic: true) }
        #expect(await server.count(older) == 2)
        // The button is there: more pages, and nothing loads.
        #expect(await inbox.snapshot.hasMore)
        #expect(await !inbox.snapshot.loadingMore)

        // Each tap is one request.
        await inbox.loadMore()
        #expect(await server.count(older) == 3)
        await inbox.loadMore(automatic: true)
        #expect(await server.count(older) == 3)

        // A refresh that fails changes nothing. One that works, as after the network returns, starts it again.
        await inbox.refresh()
        await inbox.loadMore(automatic: true)
        #expect(await server.count(older) == 4)
        await server.fail("GET", nil)
        await inbox.refresh()
        await inbox.loadMore(automatic: true)
        #expect(await server.count(older) == 6)
        #expect(await ids() == ["07", "06", "05", "04", "03", "02"])
    }

    @Test func aTapThatWorksStartsTheAutomaticLoadsAgain() async {
        await server.set(items: items(9))
        await inbox.refresh()
        await server.fail("GET", 503)
        await inbox.loadMore(automatic: true)
        await server.fail("GET", nil)
        await inbox.loadMore()
        await inbox.loadMore(automatic: true)
        #expect(await ids().count == 9)
    }

    /// A view can load each time that its state changes. So a load that fails again must not change it.
    @Test func aRefreshOfAFailedInboxChangesNothingAndARetryShowsTheLoad() async {
        await server.fail("GET", 503)
        await inbox.refresh()
        let failed = await inbox.snapshot
        await server.hold("GET")
        async let refresh: Void = inbox.refresh()
        await server.waitFor("GET", times: 2)
        #expect(await inbox.snapshot == failed)
        await server.release()
        await refresh
        #expect(await inbox.snapshot == failed)
        await server.hold("GET")
        async let retry: Void = inbox.retry()
        await server.waitFor("GET", times: 3)
        #expect(await inbox.snapshot.status == .loading)
        await server.release()
        await retry
        #expect(await inbox.snapshot == failed)
    }

    @Test func manyNewItemsLeaveNoGap() async {
        await server.set(items: items(6))
        await inbox.refresh()
        await inbox.loadMore()
        for id in ["07", "08", "09", "10"] { await server.add(.init(id: id)) }
        await inbox.refresh()
        #expect(await ids() == ["10", "09", "08"])
        for _ in 0..<3 { await inbox.loadMore() }
        #expect(await ids() == items(10).map(\.id))
    }

    @Test func anItemRemovedElsewhereGoes() async {
        await server.set(items: items(6))
        await inbox.refresh()
        await inbox.loadMore()
        await server.drop("05")
        await inbox.refresh()
        #expect(await ids() == ["06", "04", "03", "02", "01"])
    }

    @Test func aFailedFirstLoadCanBeRepeatedAndALaterFailureKeepsTheItems() async {
        await server.set(items: items(2))
        await server.fail("GET", 503)
        await inbox.refresh()
        #expect(await inbox.snapshot.status == .failed)
        #expect(await inbox.snapshot.unread == nil)
        #expect(system.badges == [])
        await server.fail("GET", nil)
        await inbox.refresh()
        await server.fail("GET", 503)
        await inbox.refresh()
        #expect(await inbox.snapshot.status == .ready)
        #expect(await ids() == ["02", "01"])
    }

    @Test func openingMarksAsReadAndTheBadgeFollows() async {
        await server.set(items: [
            .init(id: "3", link: "/chat?chat=c"), .init(id: "2", link: "https://evil.example/"), .init(id: "1"),
        ])
        await inbox.refresh()
        #expect(system.badges.last == 3)
        let shown = await inbox.snapshot.items
        #expect(await inbox.open(shown[0]) == .chat("c"))
        #expect(await inbox.open(shown[1]) == .inbox)
        #expect(await inbox.open(shown[0]) == .chat("c"))
        #expect(await inbox.snapshot.unread == 1)
        #expect(system.badges.last == 1)
        #expect(await server.items.map(\.read) == [true, true, false])
        #expect(await server.count("POST") == 2)
    }

    @Test func aReadOnAnotherDeviceFollowsWithTheNextRefresh() async {
        var chat = NotificationFakeServer.Item(id: "2", event: "approval_needed", link: "/chat?chat=c")
        await server.set(items: [chat, .init(id: "1")])
        await inbox.refresh()
        #expect(system.badges.last == 2)
        #expect(await inbox.snapshot.items[0].target == .chat("c"))
        chat.read = true
        await server.set(items: [chat, .init(id: "1")])
        await inbox.refresh()
        #expect(await inbox.snapshot.items.map(\.isUnread) == [false, true])
        #expect(await inbox.snapshot.unread == 1)
        #expect(system.badges.last == 1)
    }

    @Test func aReadShowsAtOnceAndGoesBackWhenRefused() async {
        await server.set(items: items(2))
        await inbox.refresh()
        await server.hold("POST")
        await server.fail("POST", 500)
        let first = await inbox.snapshot.items[0]
        async let open = inbox.open(first)
        await server.waitFor("POST")
        #expect(await inbox.snapshot.unread == 1)
        #expect(await !inbox.snapshot.items[0].isUnread)
        await server.release()
        _ = await open
        #expect(await inbox.snapshot.unread == 2)
        #expect(await inbox.snapshot.items[0].isUnread)
        #expect(system.badges.last == 2)
    }

    @Test func aReadDuringARefreshStaysRead() async {
        await server.set(items: items(2))
        await inbox.refresh()
        await server.hold("GET")
        async let refresh: Void = inbox.refresh()
        await server.waitFor("GET /notifications ann", times: 2)
        let first = await inbox.snapshot.items[0]
        async let open = inbox.open(first)
        await notificationEventually { await !inbox.snapshot.items[0].isUnread }
        await server.release()
        await refresh
        #expect(await !inbox.snapshot.items[0].isUnread)
        _ = await open
        #expect(await inbox.snapshot.unread == 1)
        #expect(!system.badges.dropFirst().dropFirst().contains(2))
    }

    @Test func readingAMissingItemRemovesIt() async {
        await server.set(items: items(2))
        await inbox.refresh()
        let first = await inbox.snapshot.items[0]
        await server.drop("02")
        _ = await inbox.open(first)
        #expect(await ids() == ["01"])
        #expect(await inbox.snapshot.unread == 1)
    }

    @Test func openingATargetFromAPushMarksItsItems() async {
        await inbox.refresh()
        await server.set(items: [
            .init(id: "3", link: "/chat?chat=c"), .init(id: "2", link: "/optimizations/c"),
            .init(id: "1", link: "/chat?chat=c"),
        ])
        await inbox.opened(.chat("c"))
        #expect(await server.items.map(\.read) == [true, false, true])
        #expect(await inbox.snapshot.unread == 1)
        await inbox.opened(.inbox)
        #expect(await inbox.snapshot.unread == 1)
    }

    @Test func clearRemovesAlsoTheOlderPages() async throws {
        await server.set(items: items(7))
        await inbox.refresh()
        try await inbox.clear()
        #expect(await server.items.isEmpty)
        #expect(await ids() == [])
        #expect(await inbox.snapshot.unread == 0)
        #expect(await !inbox.snapshot.hasMore)
        #expect(system.badges.last == 0)
        #expect(await server.count("DELETE") == 1)
    }

    @Test func clearKeepsAnItemThatThePersonDidNotSee() async throws {
        await server.set(items: items(7))
        await inbox.refresh()
        for id in ["08", "09", "10", "11"] { await server.add(.init(id: id)) }
        try await inbox.clear()
        #expect(await server.items.map(\.id) == ["11", "10", "09", "08"])
        #expect(await ids() == ["11", "10", "09"])
        #expect(await inbox.snapshot.unread == 4)
    }

    @Test func clearRemovesOlderItemsWhenEachShownItemIsGone() async throws {
        await server.set(items: items(9))
        await inbox.refresh()
        for id in ["09", "08", "07"] { await server.drop(id) }
        try await inbox.clear()
        #expect(await server.items.isEmpty)
        #expect(await ids() == [])
        #expect(await inbox.snapshot.unread == 0)
    }

    @Test func clearKeepsANewItemWhenEachShownItemIsGone() async throws {
        await server.set(items: items(9))
        await inbox.refresh()
        for id in ["09", "08", "07"] { await server.drop(id) }
        await server.add(.init(id: "10"))
        try await inbox.clear()
        #expect(await server.items.map(\.id) == ["10"])
        #expect(await ids() == ["10"])
    }

    /// Product news has the date of its file, so a new item can arrive below the shown ones.
    @Test func clearKeepsALateItemWithAnOldDate() async throws {
        await server.set(items: ["06", "04", "02"].map { .init(id: $0) })
        await inbox.refresh()
        await server.set(items: ["06", "05", "04", "02", "01"].map { .init(id: $0) })
        try await inbox.clear()
        #expect(await server.items.map(\.id) == ["05", "01"])
    }

    @Test func aRefusedClearKeepsTheItemsAndThrows() async {
        await server.set(items: items(2))
        await inbox.refresh()
        await server.fail("DELETE", 503)
        await #expect(throws: NotificationTransportError.status(503)) { try await inbox.clear() }
        #expect(await ids() == ["02", "01"])
        #expect(await !inbox.snapshot.clearing)
        #expect(await inbox.snapshot.unread == 2)
    }

    @Test func aLateAnswerAfterCloseChangesNoBadge() async {
        await server.set(items: items(2))
        await server.hold("GET")
        async let refresh: Void = inbox.refresh()
        await server.waitFor("GET")
        await inbox.close()
        await server.release()
        await refresh
        #expect(system.badges == [])
    }

    @Test func updatesGiveTheNewestSnapshot() async {
        await server.set(items: items(2))
        await inbox.refresh()
        var updates = inbox.updates.makeAsyncIterator()
        #expect(await updates.next()?.unread == 2)
        await inbox.close()
        #expect(await updates.next() == nil)
    }
}
