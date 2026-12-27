import Foundation
import Testing

@testable import SkynetCore

@Suite struct NotificationLineTests {
    private let english = Locale(identifier: "en_US")

    private func item(_ event: String, title: String = "My run", facts: String = "{}") throws -> NotificationItem {
        try JSONDecoder().decode(
            NotificationItem.self,
            from: Data(
                """
                {"id": "n", "event_type": "\(event)", "title": "\(title)", "facts": \(facts), "link": null,
                 "urgent": false, "created_at": "2026-01-02T03:04:05Z", "read_at": null}
                """.utf8))
    }

    @Test(arguments: [
        ("finished", "{}", "finished_plain", []),
        ("finished", #"{"score": 0.7553571}"#, "finished", ["0.755"]),
        ("finished", #"{"score": 1, "delta": 0.25}"#, "finished_delta", ["1", "+0.25"]),
        ("finished", #"{"score": 1200, "delta": -0.0625}"#, "finished_delta", ["1,200", "-0.063"]),
        ("finished", #"{"delta": 1}"#, "finished_plain", []),
        ("finished", #"{"no_score": true, "score": 1}"#, "finished_no_score", []),
        ("finished", #"{"stop_cause": "sandbox_traffic", "no_score": true}"#, "finished_traffic", []),
        ("finished", #"{"stop_cause": "sandbox_traffic_unmeasured"}"#, "finished_traffic", []),
        ("finished", #"{"stop_cause": "other", "score": 2}"#, "finished", ["2"]),
        ("new_best", "{}", "new_best_plain", []),
        ("new_best", #"{"score": 0.5}"#, "new_best", ["0.5"]),
        ("new_best", #"{"score": 0.5, "delta": 0}"#, "new_best_delta", ["0.5", "0"]),
        ("new_best", #"{"score": 0.5, "stop_cause": "sandbox_traffic"}"#, "new_best", ["0.5"]),
        ("failed", "{}", "failed_plain", []),
        ("failed", #"{"duration": 42, "detail": "KeyError: secret"}"#, "failed", ["42 sec"]),
        ("failed", #"{"duration": 300}"#, "failed", ["5 min"]),
        ("failed", #"{"duration": 5400}"#, "failed", ["1.5 hr"]),
        ("stuck", "{}", "stuck_plain", []),
        ("stuck", #"{"score": 0.5}"#, "stuck", ["0.5"]),
        ("budget_near", #"{"spent": 4}"#, "budget_near_plain", []),
        ("budget_near", #"{"spent": 4, "limit": 5.5}"#, "budget_near", ["$4.00", "$5.50"]),
        ("shared", "{}", "shared_plain", []),
        ("shared", #"{"actor": ""}"#, "shared_plain", []),
        ("shared", #"{"actor": "sam", "kind": "invite"}"#, "shared_invite", ["sam"]),
        ("shared", #"{"actor": "sam", "kind": "role"}"#, "shared_role", ["sam"]),
        ("shared", #"{"actor": "sam", "kind": "transfer"}"#, "shared_transfer", ["sam"]),
        ("shared", #"{"actor": "sam", "kind": "new"}"#, "shared_invite", ["sam"]),
        ("a_new_type", "{}", "other", []),
    ] as [(String, String, String, [String])])
    func wording(event: String, facts: String, name: String, arguments: [String]) throws {
        let line = try item(event, facts: facts).line(locale: english)
        #expect(line == .catalog("mobile.inbox.item.\(name)", arguments))
    }

    @Test func theSecondLineIsTheRunNameAndNeverTheError() throws {
        #expect(try item("failed", facts: #"{"detail": "KeyError: secret"}"#).secondLine == "My run")
        #expect(try item("finished", title: "").secondLine == nil)
    }

    @Test func newsShowsItsHeadlineAndText() throws {
        let news = try item("product_news", title: "Hello", facts: #"{"detail": "Body"}"#)
        #expect(news.line(locale: english) == .text("Hello"))
        #expect(news.secondLine == "Body")
    }

    @Test(arguments: ["approval_needed", "question", "answer_ready"])
    func aChatEventHasOnlyItsFixedText(event: String) throws {
        let chat = try item(event, title: "First prompt", facts: #"{"detail": "rm -rf"}"#)
        #expect(chat.line(locale: english) == .catalog("mobile.push.event.\(event)", []))
        #expect(chat.secondLine == nil)
    }

    @Test func theScreenFollowsTheSnapshot() throws {
        var snapshot = InboxSnapshot.initial
        #expect(snapshot.content == .loading)
        #expect(!snapshot.canClear(isOffline: false))
        snapshot.status = .failed
        #expect(snapshot.content == .failed)
        snapshot.status = .ready
        #expect(snapshot.content == .empty)
        snapshot.items = [try item("finished")]
        #expect(snapshot.content == .items)
        #expect(snapshot.canClear(isOffline: false))
        #expect(!snapshot.canClear(isOffline: true))
        snapshot.clearing = true
        #expect(!snapshot.canClear(isOffline: false))
    }
}
