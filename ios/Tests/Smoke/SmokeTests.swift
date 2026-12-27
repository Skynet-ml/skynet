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
        XCTAssertTrue(app.staticTexts["Your account was deleted."].waitForExistence(timeout: Self.wait))
    }

    @MainActor func testAnOldVersionSeesOnlyTheUpdateScreen() {
        let app = launch("-fakeMinimumVersion", "999.0.0")
        XCTAssertTrue(app.staticTexts["Update required"].waitForExistence(timeout: Self.wait))
        XCTAssertFalse(app.buttons["continue"].exists)
    }

    @MainActor func testAMoneyErrorShowsNoServerText() {
        let codes = [
            "billing.insufficient_funds", "budget.insufficient", "artifacts.runtime.cap_reached", "billing.later",
        ]
        for code in codes {
            let app = launch("-fakeWalletError", code)
            signIn(app)
            app.tabBars.buttons["Account"].tap()
            XCTAssertTrue(app.buttons["Try again"].waitForExistence(timeout: Self.wait))
            let texts = app.staticTexts.allElementsBoundByIndex.map(\.label).joined(separator: "\n").lowercased()
            for word in ["add funds", "add credit", "top up", "price", "$", "http"] {
                XCTAssertFalse(texts.contains(word), "\(code): \(word)")
            }
            app.terminate()
        }
    }
}

extension XCUIApplication {
    /// Returns the button with this identifier after it is on the visible part of the screen.
    @MainActor fileprivate func scrollUntilHittable(_ identifier: String) -> XCUIElement {
        let button = buttons[identifier]
        XCTAssertTrue(button.waitForExistence(timeout: 30))
        for _ in 0..<5 where !button.isHittable { swipeUp() }
        return button
    }
}
