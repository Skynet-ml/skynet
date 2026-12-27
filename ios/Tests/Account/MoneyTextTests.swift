#if canImport(UIKit)
import Foundation
import SkynetCore
import Testing
@testable import Skynet

/// The app never asks for money: no text names a price, a payment or a way to add credit.
@Suite struct MoneyTextTests {
    private static func asksForMoney(_ text: String) -> Bool {
        // `%1$@` is a placeholder and not a price.
        let words = text.replacing(/%[0-9]+\$/, with: "%")
        let forbidden =
            /add (funds|credit)|top.?up|[$€£₪]|\bpric(e|es|ing)\b|\b(pay|payment|buy|purchase|checkout)\b|https?:/
        return words.contains(forbidden.ignoresCase())
    }

    /// Each code that the server sends when there is not enough money.
    static let codes = [
        "billing.insufficient_funds", "billing.insufficient_balance", "budget.insufficient", "budget.below_minimum",
        "submit.preflight.no_funds", "submit.preflight.no_funds_more", "submit.preflight.no_funds_preview",
        "submit.preflight.no_wallet", "submit.preflight.cannot_fund", "submit.preflight.budget_setup",
        "submit.preflight.budget_exhausted", "submit.preflight.budget_limit", "submit.preflight.budget_sandboxes",
        "artifacts.bridge.cap_reached", "artifacts.runtime.cap_reached", "billing.a_later_code",
    ]

    @Test func theCheckFindsATextThatAsksForMoney() {
        for text in ["Add funds", "add credit", "Top up", "$5", "a price", "https://a.example/checkout"] {
            #expect(Self.asksForMoney(text), "\(text)")
        }
        #expect(!Self.asksForMoney("We sent a code to %1$@."))
    }

    @Test func noEnglishTextAsksForMoney() throws {
        let texts = try english()
        #expect(texts.count > 60)
        for (key, value) in texts { #expect(!Self.asksForMoney(value), "\(key): \(value)") }
    }

    @Test(arguments: codes) func aMoneyErrorShowsAFactOfTheApp(code: String) throws {
        let body = #"{"code": "\#(code)", "detail": "Your balance is empty. Add funds to start."}"#
        let failure = RequestFailure(SessionResponse(status: 402, body: Data(body.utf8)))
        guard case .money = failure else {
            Issue.record("\(code) is not a money error")
            return
        }
        let text = try #require(try english()[failure.textKey])
        #expect(!text.isEmpty && !Self.asksForMoney(text))
    }

    /// Every value of the English texts in the built app, also each plural form.
    private func english() throws -> [String: String] {
        let path = try #require(Bundle.main.path(forResource: "en", ofType: "lproj"))
        var texts: [String: String] = [:]
        for type in ["strings", "stringsdict"] {
            let file = URL(filePath: path).appending(path: "Localizable.\(type)")
            guard let content = NSDictionary(contentsOf: file) as? [String: Any] else { continue }
            for (key, value) in content { texts[key] = strings(in: value).joined(separator: " ") }
        }
        return texts
    }

    private func strings(in value: Any) -> [String] {
        if let text = value as? String { return [text] }
        return (value as? [String: Any])?.values.flatMap(strings) ?? []
    }
}
#endif
