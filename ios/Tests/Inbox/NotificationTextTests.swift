import Foundation
import SkynetCore
import SkynetUI
import Testing
@testable import Skynet

/// Reads the texts of the inbox and the notification settings that the built app holds.
@Suite struct NotificationTextTests {
    private static let items: [(name: String, arguments: Int)] = [
        ("finished", 1), ("finished_delta", 2), ("finished_plain", 0), ("finished_no_score", 0),
        ("finished_traffic", 0),
        ("new_best", 1), ("new_best_delta", 2), ("new_best_plain", 0), ("failed", 1), ("failed_plain", 0),
        ("stuck", 1), ("stuck_plain", 0), ("budget_near", 2), ("budget_near_plain", 0),
        ("shared_invite", 1), ("shared_role", 1), ("shared_transfer", 1), ("shared_plain", 0), ("other", 0),
        ("approval_needed", 0), ("question", 0), ("answer_ready", 0),
    ]

    @Test func eachLineHasItsTextAndItsArguments() {
        for item in Self.items {
            let arguments = Array(["first", "second"].prefix(item.arguments))
            let key = "mobile.inbox.item.\(item.name)"
            let text = NotificationLine.catalog(key, arguments).localized
            #expect(!text.contains("%") && !text.contains("mobile."), "\(text)")
            for argument in arguments { #expect(text.contains(argument), "\(text)") }
        }
    }

    @Test func eachEventHasAName() {
        for event in PushPreferences.eventTypes {
            let key = PushPreferences.Row(eventType: event, isOn: true).labelKey
            #expect(Localized.text(key) != key)
        }
    }
}
