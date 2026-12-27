import XCTest

final class SmokeTests: XCTestCase {
    @MainActor func testTheAppStarts() {
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 30))
    }
}
