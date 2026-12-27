import Foundation
import SkynetCore
import Testing
@testable import Skynet

@MainActor @Suite struct InboxModelTests {
    private static let page = """
        {"items": [{"id": "n", "event_type": "finished", "title": "A run", "facts": {}, "link": "/optimizations/r",
          "urgent": false, "created_at": "2026-01-02T03:04:05Z", "read_at": null}], "next_cursor": null}
        """

    private func model(_ answers: [String: String]) -> InboxModel {
        InboxModel(
            inbox: Inbox(
                account: stubNotificationAccount, transport: StubNotificationTransport(answers: answers),
                system: StubNotificationSystem()))
    }

    @Test func followsTheInboxAndOpensAnItem() async throws {
        let model = model([
            "GET /notifications": Self.page, "GET /notifications/unread-count": #"{"focused": 1, "everything": 1}"#,
            "POST /notifications/n/read": #"{"marked": 1}"#,
        ])
        #expect(model.snapshot.content == .loading)
        await model.refresh()
        #expect(await pushEventually { model.snapshot.unread == 1 })
        #expect(model.open(try #require(model.snapshot.items.first)) == .run("r"))
        #expect(await pushEventually { model.snapshot.unread == 0 })
        await model.clear()
        #expect(model.clearFailed)
        #expect(model.snapshot.items.count == 1)
        model.closeClearError()
        #expect(!model.clearFailed)
    }

    @Test func showsALoadFailure() async {
        let model = model([:])
        await model.refresh()
        #expect(await pushEventually { model.snapshot.content == .failed })
    }
}
