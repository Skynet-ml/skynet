import XCTest

/// Uses the server inside the development build, `App/Development/FakeServer.swift`.
final class SmokeTests: XCTestCase {
    private static let wait: TimeInterval = 30

    override func setUp() { continueAfterFailure = false }

    @MainActor private func launch(_ arguments: String...) -> XCUIApplication {
        let app = XCUIApplication()
        // iOS reads `-push.declined YES` as a user default, so no question about notifications covers a screen.
        app.launchArguments =
            ["-fakeServer", "-AppleLanguages", "(en)", "-AppleLocale", "en_US", "-push.declined", "YES"] + arguments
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
        app.buttons["submit-email"].tap()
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
        XCTAssertTrue(app.buttons["submit-email"].waitForExistence(timeout: Self.wait))
    }

    /// The answers come from `Features/Chat/ChatFakeServer.swift`.
    @MainActor func testAPersonSendsAMessageAndApprovesACommand() {
        let app = launch()
        signIn(app)
        app.tabBars.buttons["Chat"].tap()
        XCTAssertTrue(app.buttons["new-chat"].waitForExistence(timeout: Self.wait))
        app.buttons["new-chat"].tap()
        let draft = app.descendants(matching: .any).matching(identifier: "chat-draft").firstMatch
        XCTAssertTrue(draft.waitForExistence(timeout: Self.wait))
        draft.tap()
        draft.typeText("Say hello")
        app.buttons["chat-send"].tap()
        XCTAssertTrue(app.buttons["not-now-ai"].waitForExistence(timeout: Self.wait))
        app.scrollUntilHittable("allow-ai").tap()

        XCTAssertTrue(app.element(saying: "echo hello").waitForExistence(timeout: Self.wait))
        let confirm = app.buttons["Confirm"]
        XCTAssertTrue(confirm.waitForExistence(timeout: Self.wait))
        // The button takes no tap in its first moment.
        let isEnabled = expectation(for: NSPredicate(format: "isEnabled == true"), evaluatedWith: confirm)
        wait(for: [isEnabled], timeout: Self.wait)
        confirm.tap()
        XCTAssertTrue(app.element(saying: "The command ran.").waitForExistence(timeout: Self.wait))
        XCTAssertFalse(confirm.exists)
    }

    /// The computer is `Features/Computers/ComputerFakeServer.swift`. It has real keys and encryption.
    @MainActor func testAPersonPairsAComputerAndApprovesACommand() {
        let app = launch()
        signIn(app)
        app.tabBars.buttons["Chat"].tap()
        app.scrollUntilHittable("Add a computer").tap()
        XCTAssertTrue(app.buttons["Type the code"].waitForExistence(timeout: Self.wait))
        app.buttons["Type the code"].tap()
        type("00000000000000000000000000", in: app)
        tapWhenEnabled("Pair", in: app)
        tapWhenEnabled("Yes, the same", in: app)
        tapWhenEnabled("Done", in: app)

        let computer = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Studio")).firstMatch
        XCTAssertTrue(computer.waitForExistence(timeout: Self.wait))
        computer.tap()
        tapWhenEnabled("computer-chat", in: app)
        XCTAssertTrue(app.element(saying: "Clean up").waitForExistence(timeout: Self.wait))
        XCTAssertTrue(app.element(saying: "rm -rf build").waitForExistence(timeout: Self.wait))
        // With no consent for AI, the phone can read and deny, but not approve.
        let approve = app.buttons["Approve once"]
        XCTAssertTrue(approve.waitForExistence(timeout: Self.wait))
        XCTAssertFalse(approve.isEnabled)
        tapWhenEnabled("computer-allow-ai", in: app)
        XCTAssertTrue(app.buttons["not-now-ai"].waitForExistence(timeout: Self.wait))
        app.scrollUntilHittable("allow-ai").tap()

        tapWhenEnabled("Approve once", in: app)
        XCTAssertTrue(app.element(saying: "The build folder is gone.").waitForExistence(timeout: Self.wait))
        XCTAssertFalse(approve.exists)

        // A new chat from the page of the computer opens after its start.
        app.navigationBars.buttons.element(boundBy: 0).tap()
        tapWhenEnabled("new-computer-chat", in: app)
        tapWhenEnabled("new-chat-folder", in: app)
        // The name has marks for its direction.
        let folder = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "web")).firstMatch
        XCTAssertTrue(folder.waitForExistence(timeout: Self.wait))
        folder.tap()
        let text = app.descendants(matching: .any).matching(identifier: "new-chat-text").firstMatch
        XCTAssertTrue(text.waitForExistence(timeout: Self.wait))
        text.tap()
        text.typeText("Say hello")
        tapWhenEnabled("new-chat-send", in: app)
        XCTAssertTrue(app.element(saying: "Hello from Studio").waitForExistence(timeout: Self.wait))
    }

    /// The answers come from `Features/RunSetup/RunSetupFakeServer.swift` and from the fake chat server.
    @MainActor func testAPersonGoesFromARepositoryToAStartedRun() {
        let app = launch()
        signIn(app)
        XCTAssertTrue(app.buttons["new-run"].waitForExistence(timeout: Self.wait))
        app.buttons["new-run"].tap()
        let repository = app.element(saying: "octo/parser")
        XCTAssertTrue(repository.waitForExistence(timeout: Self.wait))
        repository.tap()
        tapWhenEnabled("setup-continue", in: app)

        for (field, text) in [("setup-goal", "A faster parser"), ("setup-measure", "The time of the test")] {
            let field = app.descendants(matching: .any).matching(identifier: field).firstMatch
            XCTAssertTrue(field.waitForExistence(timeout: Self.wait))
            field.tap()
            field.typeText(text)
        }
        tapWhenEnabled("setup-continue", in: app)
        // The goal is the first text for the AI, so the consent comes before it.
        XCTAssertTrue(app.buttons["not-now-ai"].waitForExistence(timeout: Self.wait))
        app.scrollUntilHittable("allow-ai").tap()
        // The agent asks for an approval in the chat of the setup.
        XCTAssertTrue(app.element(saying: "echo hello").waitForExistence(timeout: Self.wait))
        tapWhenEnabled("Confirm", in: app)
        XCTAssertTrue(app.element(saying: "The command ran.").waitForExistence(timeout: Self.wait))
        tapWhenEnabled("setup-review", in: app)

        XCTAssertTrue(app.element(saying: "Make the parser faster").waitForExistence(timeout: Self.wait))
        tapWhenEnabled("setup-continue", in: app)
        XCTAssertTrue(app.element(saying: "$3.00").waitForExistence(timeout: Self.wait))
        let slide = app.descendants(matching: .any).matching(identifier: "setup-slide").firstMatch
        XCTAssertTrue(slide.waitForExistence(timeout: Self.wait))
        slide.coordinate(withNormalizedOffset: CGVector(dx: 0.05, dy: 0.5))
            .press(forDuration: 0.1, thenDragTo: slide.coordinate(withNormalizedOffset: CGVector(dx: 1, dy: 0.5)))
        XCTAssertTrue(app.element(saying: "The run started").waitForExistence(timeout: Self.wait))
        // Only this screen offers the run, and not also the banner of the Runs tab behind it.
        XCTAssertEqual(app.buttons.matching(NSPredicate(format: "label == %@", "Open the run")).count, 1)
        tapWhenEnabled("setup-open-run", in: app)
        // The tab bar is no proof: it exists also behind the setup screen. The title has marks for its direction.
        let page = app.navigationBars.matching(NSPredicate(format: "identifier CONTAINS %@", "run-1")).element
        XCTAssertTrue(page.waitForExistence(timeout: Self.wait))
    }

    @MainActor private func tapWhenEnabled(_ button: String, in app: XCUIApplication) {
        let button = app.buttons[button]
        XCTAssertTrue(button.waitForExistence(timeout: Self.wait))
        let isEnabled = expectation(for: NSPredicate(format: "isEnabled == true"), evaluatedWith: button)
        wait(for: [isEnabled], timeout: Self.wait)
        for _ in 0..<5 where !button.isHittable { app.swipeUp() }
        button.tap()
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

    @MainActor func testAPhoneRemovedOnTheWebGoesToSignInOnReturn() {
        // The tabs get the first answer, and the return to the app gets the second one.
        let app = launch("-fakeWalletErrors", "billing.insufficient_funds:402,desktop.link_revoked:401")
        signIn(app)
        app.tabBars.buttons["Account"].tap()
        XCTAssertTrue(app.element(saying: "Your balance is too low for this.").waitForExistence(timeout: Self.wait))
        XCUIDevice.shared.press(.home)
        app.activate()
        XCTAssertTrue(app.element(saying: "This phone is no longer signed in.").waitForExistence(timeout: Self.wait))
        XCTAssertTrue(app.buttons["submit-email"].exists)
    }

    @MainActor func testAnOldVersionSeesOnlyTheUpdateScreen() {
        let app = launch("-fakeMinimumVersion", "999.0.0")
        XCTAssertTrue(app.staticTexts["Update required"].waitForExistence(timeout: Self.wait))
        XCTAssertFalse(app.buttons["submit-email"].exists)
    }

    /// Each money code of the backend and one unknown code. `BalanceTests` in SkynetCore has the same codes.
    ///
    /// Codes that come without an HTTP error have 409 here, because only 402 changes the text. Two texts in
    /// sequence differ, so the test sees each new answer.
    private static let moneyErrors: [(error: String, fact: String)] = {
        let balanceTooLow = "Your balance is too low for this."
        let limitReached = "Not enough is left of the spending limit for this."
        let limitTooLow = "The spending limit is too low for this."
        let notCovered = "Your balance or the spending limit doesn't cover this."
        return [
            ("billing.insufficient_funds:402", balanceTooLow),
            ("budget.below_minimum:409", limitTooLow),
            ("continuous.paused_funds:409", balanceTooLow),
            ("budget.invalid:422", limitTooLow),
            ("submit.preflight.no_funds:409", balanceTooLow),
            ("optimization.resume_budget_projected:409", limitTooLow),
            ("submit.preflight.no_funds_more:409", balanceTooLow),
            ("submit.preflight.budget_setup:409", limitTooLow),
            ("submit.preflight.no_funds_preview:409", balanceTooLow),
            ("submit.preflight.budget_limit:409", limitTooLow),
            ("submit.preflight.no_wallet:409", balanceTooLow),
            ("submit.preflight.budget_sandboxes:409", limitTooLow),
            ("submit.preflight.cannot_fund:409", balanceTooLow),
            ("artifacts.bridge.cap_reached:402", limitReached),
            ("budget.insufficient:402", notCovered),
            ("artifacts.runtime.cap_reached:402", limitReached),
            ("artifacts.bridge.budget_needed:409", notCovered),
            ("submit.preflight.budget_exhausted:409", limitReached),
            ("artifacts.runtime.budget_needed:409", notCovered),
            ("billing.insufficient_funds:402", balanceTooLow),
            ("billing.a_later_code:402", notCovered),
        ]
    }()

    @MainActor func testAMoneyErrorShowsNoServerText() throws {
        let app = launch("-fakeWalletErrors", Self.moneyErrors.map(\.error).joined(separator: ","))
        signIn(app)
        app.tabBars.buttons["Account"].tap()
        for (index, (error, fact)) in Self.moneyErrors.enumerated() {
            if index > 0 { app.buttons["balance-failure"].tap() }
            XCTAssertTrue(app.element(saying: fact).waitForExistence(timeout: Self.wait), error)
            let texts = try app.snapshot().labels.joined(separator: "\n").lowercased()
            XCTAssertTrue(texts.contains(fact.lowercased()), error)
            for word in ["add funds", "add credit", "top up", "price", "$", "http"] {
                XCTAssertFalse(texts.contains(word), "\(error): \(word)")
            }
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

extension XCUIElementSnapshot {
    /// The labels of all elements. A banner is one combined element and not a static text.
    fileprivate var labels: [String] { [label] + children.flatMap { $0.labels } }
}
