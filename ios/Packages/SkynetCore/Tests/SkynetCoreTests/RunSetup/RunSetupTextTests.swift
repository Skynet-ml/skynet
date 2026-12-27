import Foundation
import Testing

@testable import SkynetCore

@MainActor
struct RunSetupTextTests {
    @Test(arguments: [
        ("3", 300), ("3.5", 350), ("3,50", 350), (" 12.05 ", 1205), ("٣٫٥", 350), ("999999.99", 99_999_999),
        ("0.01", 1), ("", nil), ("0", nil), ("0.00", nil), (".5", nil), ("-3", nil), ("3.555", nil), ("1.2.3", nil),
        ("3a", nil), ("1 000", nil), ("$3", nil), ("1234567", nil),
    ])
    func anAmountIsReadWholeOrNotAtAll(text: String, cents: Int?) {
        #expect(RunSetupLimit.cents(from: text) == cents)
    }

    @Test(arguments: [(300, "3"), (350, "3.50"), (1205, "12.05"), (1, "0.01")])
    func theFieldStartsWithTheLimit(cents: Int, text: String) {
        #expect(RunSetupLimit.text(cents: cents) == text)
        #expect(RunSetupLimit.cents(from: text) == cents)
    }

    @Test func theHandleFollowsTheReadingDirection() {
        let left = RunSetupSlide(trackWidth: 300, handleWidth: 50, isRightToLeft: false)
        #expect(left.distance(translation: 100) == 100)
        #expect(left.distance(translation: -100) == 0)
        #expect(left.distance(translation: 900) == 250)
        #expect(left.position(distance: 100) == 100)
        let right = RunSetupSlide(trackWidth: 300, handleWidth: 50, isRightToLeft: true)
        #expect(right.distance(translation: -100) == 100)
        #expect(right.distance(translation: 100) == 0)
        #expect(right.position(distance: 0) == 250)
        #expect(right.position(distance: 250) == 0)
    }

    @Test func onlyAFullSlideStarts() {
        let slide = RunSetupSlide(trackWidth: 300, handleWidth: 50, isRightToLeft: false)
        #expect(!slide.completes(distance: 0))
        #expect(!slide.completes(distance: 200))
        #expect(slide.completes(distance: 230))
        #expect(!RunSetupSlide(trackWidth: 0, handleWidth: 50, isRightToLeft: false).completes(distance: 0))
    }

    @Test func aPartForTheComputerIsNotAlsoMissing() {
        var state = RunSetupReviewModel.State()
        state.review = try? RunSetupContract.review(
            SetupJSON([
                "revision": 1, "ready": false, "missing": ["repo_path", "metric_code"],
                "secrets": [["name": "TOKEN", "issue": "not_saved"]],
            ]))
        #expect(state.missing == [.missing(.metric)])
        #expect(state.onComputer.map(\.text.key) == [
            "mobile.run_setup.computer.local_folder", "mobile.run_setup.computer.new_secret_named",
        ])
        #expect(state.onComputer.last?.text.argument == "TOKEN")
        #expect(state.fixable == [.limitMissing])
    }

    @Test func aRefusalOfTheServerHasASharedText() {
        let keys = [401, 403, 429, 503, 418].map { RunSetupProblem.other(status: $0).text.key }
        #expect(
            keys == [
                "errors.session_expired", "errors.forbidden", "errors.rate_limit", "errors.server", "errors.generic",
            ])
    }

    @Test func theStoreKeepsEachPersonApart() throws {
        let name = "run-setup-tests"
        let defaults = try #require(UserDefaults(suiteName: name))
        defaults.removePersistentDomain(forName: name)
        defer { defaults.removePersistentDomain(forName: name) }
        let store = RunSetupStore(defaults: defaults, account: "dana")
        let start = RunSetupPendingStart(
            key: "k", conversationID: "c", writer: store.writer, revision: 1, limitCents: 5, payments: [],
            secretIDs: [])
        store.keep(start, conversationID: "c")
        store.recent = [.init(repository: "octo/parser", branch: "main")]

        let again = RunSetupStore(defaults: defaults, account: "dana")
        #expect(again.writer == store.writer)
        #expect(again.writer.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") })
        #expect(again.writer.count <= 64)
        #expect(again.pendingStarts == ["c": start])
        #expect(again.recent == [.init(repository: "octo/parser", branch: "main")])
        let other = RunSetupStore(defaults: defaults, account: "noa")
        #expect(other.pendingStarts.isEmpty && other.recent.isEmpty)
        again.keep(nil, conversationID: "c")
        #expect(again.pendingStarts.isEmpty)
        again.removeAll()
        #expect(again.recent.isEmpty)
    }
}
