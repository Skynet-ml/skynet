import Foundation
import Testing
@testable import SkynetUI

@Suite struct LocalizedTests {
    static let languages = [
        "en", "he", "ar", "fa", "zh-Hans", "yue", "fr", "de", "hi", "it", "ja", "ko", "pt", "ru", "es", "tr", "uk",
    ]

    @Test func textWithoutArgumentsKeepsItsPercentSign() {
        #expect(Localized.format("100%", [], locale: Locale(identifier: "en")) == "100%")
    }

    @Test func argumentsFollowTheirPosition() {
        let locale = Locale(identifier: "en")
        #expect(Localized.format("%2$@ (%1$lld%%)", [30, "main.py"], locale: locale) == "main.py (30%)")
    }

    @Test func valueKeepsItsOrderInRightToLeftText() {
        #expect(Localized.isolate("main.py", in: Locale(identifier: "he")) == "\u{2068}main.py\u{2069}")
        #expect(Localized.isolate("main.py", in: Locale(identifier: "en")) == "main.py")
    }

    /// 1 January 1970 with a number of 1234, in every full language of the app.
    @Test(arguments: languages) func digitsAreWestern(language: String) {
        let locale = Localized.westernDigits(Locale(identifier: language))
        #expect(1234.formatted(.number.locale(locale)).filter(\.isNumber) == "1234")
        #expect(Self.epoch(locale).contains("1"))
    }

    @Test(arguments: [
        ("en", "1,234", "January 1, 1970"),
        ("he", "1,234", "1 בינואר 1970"),
        ("ar", "1,234", "1 يناير، 1970"),
    ])
    func numberAndDateReadAsInTheLanguage(language: String, number: String, date: String) {
        let locale = Localized.westernDigits(Locale(identifier: language))
        #expect(1234.formatted(.number.locale(locale)) == number)
        #expect(Self.epoch(locale) == date)
    }

    private static func epoch(_ locale: Locale) -> String {
        var style = Date.FormatStyle(date: .long, time: .omitted, locale: locale)
        style.timeZone = .gmt
        return Date(timeIntervalSince1970: 0).formatted(style)
    }
}
