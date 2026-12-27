import XCTest

/// Uses the server inside the development build, `App/Development/FakeServer.swift`.
final class SmokeTests: XCTestCase {
    private static let wait: TimeInterval = 30

    override func setUp() { continueAfterFailure = false }

    @MainActor private func launch(_ arguments: String...) -> XCUIApplication {
        let app = XCUIApplication()
        app.launchArguments = ["-fakeServer", "-AppleLanguages", "(en)", "-AppleLocale", "en_US"] + arguments
        app.launch()
        return app
    }

    @MainActor private func type(_ text: String, in app: XCUIApplication) {
        let field = app.textFields.firstMatch
        XCTAssertTrue(field.waitForExistence(timeout: Self.wait))
        field.tap()
        field.typeText(text)
    }

    @MainActor private func signIn(_ app: XCUIApplication) {
        type("person@example.com", in: app)
        app.buttons["continue"].tap()
        XCTAssertTrue(app.buttons["submit-code"].waitForExistence(timeout: Self.wait))
        type("123456", in: app)
        app.buttons["submit-code"].tap()
        XCTAssertTrue(app.tabBars.buttons["Runs"].waitForExistence(timeout: Self.wait))
    }

    @MainActor func testAPersonSignsInAndSeesFourTabs() {
        let app = launch()
        signIn(app)
        for tab in ["Runs", "Chat", "Inbox", "Account"] {
            app.tabBars.buttons[tab].tap()
            XCTAssertTrue(app.navigationBars[tab].waitForExistence(timeout: Self.wait))
        }
        app.scrollUntilHittable("sign-out").tap()
        app.alerts.buttons["Sign out"].tap()
        XCTAssertTrue(app.buttons["continue"].waitForExistence(timeout: Self.wait))
    }

    @MainActor func testAPersonDeletesTheAccount() {
        let app = launch()
        signIn(app)
        app.tabBars.buttons["Account"].tap()
        app.scrollUntilHittable("delete-account").tap()
        XCTAssertTrue(app.buttons["send-delete-code"].waitForExistence(timeout: Self.wait))
        app.buttons["send-delete-code"].tap()
        XCTAssertTrue(app.buttons["submit-code"].waitForExistence(timeout: Self.wait))
        type("123456", in: app)
        app.buttons["submit-code"].tap()
        XCTAssertTrue(app.element(saying: "Your account was deleted.").waitForExistence(timeout: Self.wait))
    }

    @MainActor func testAnOldVersionSeesOnlyTheUpdateScreen() {
        let app = launch("-fakeMinimumVersion", "999.0.0")
        XCTAssertTrue(app.staticTexts["Update required"].waitForExistence(timeout: Self.wait))
        XCTAssertFalse(app.buttons["continue"].exists)
    }

    @MainActor func testAMoneyErrorShowsNoServerText() {
        let facts = [
            "billing.insufficient_funds": "Your balance is too low for this.",
            "budget.insufficient": "Your balance or the spending limit doesn't cover this.",
            "artifacts.runtime.cap_reached": "This reached its spending limit and stopped.",
            "billing.later": "Your balance or the spending limit doesn't cover this.",
        ]
        for (code, fact) in facts {
            let app = launch("-fakeWalletError", code)
            signIn(app)
            app.tabBars.buttons["Account"].tap()
            XCTAssertTrue(app.element(saying: fact).waitForExistence(timeout: Self.wait))
            // Each kind of element: a banner is one combined element and not a static text.
            let texts = app.descendants(matching: .any).allElementsBoundByIndex
                .map(\.label).joined(separator: "\n").lowercased()
            for word in ["add funds", "add credit", "top up", "price", "$", "http"] {
                XCTAssertFalse(texts.contains(word), "\(code): \(word)")
            }
            app.terminate()
        }
    }
}

extension XCUIApplication {
    /// Finds a text also inside a combined element. A banner reads as "Note, Your account was deleted.".
    @MainActor fileprivate func element(saying text: String) -> XCUIElement {
        descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }

    /// Returns the list row with this identifier after it is on the visible part of the screen.
    /// A row is a combined element, so its type is not certain.
    @MainActor fileprivate func scrollUntilHittable(_ identifier: String) -> XCUIElement {
        let row = descendants(matching: .any).matching(identifier: identifier).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 30))
        for _ in 0..<5 where !row.isHittable { swipeUp() }
        return row
    }
}
