import CoreText
import Foundation
import Testing
import UIKit

/// Reads the texts and fonts that the built app holds.
@Suite struct StringCatalogTests {
    /// The same list as `IOS_KEY_PREFIXES` in scripts/generate_i18n.py.
    static let prefixes = ["mobile.", "clipboard.", "errors."]

    static let languages = [
        "en", "he", "ar", "fa", "zh-Hans", "yue", "fr", "de", "hi", "it", "ja", "ko", "pt", "ru", "es", "tr", "uk",
    ]

    @Test func appHoldsOnlyKeysWithAListedPrefix() throws {
        let shipped = Bundle.main.localizations.filter { $0 != "Base" }
        #expect(Set(shipped).isSuperset(of: Self.languages))
        let files = ["strings", "stringsdict"].flatMap { type in
            shipped.compactMap { language in
                Bundle.main.url(
                    forResource: "Localizable", withExtension: type, subdirectory: nil, localization: language
                )
            }
        }
        #expect(files.count >= shipped.count)
        for file in files {
            let texts = try #require(NSDictionary(contentsOf: file) as? [String: Any])
            #expect(!texts.isEmpty)
            for key in texts.keys {
                #expect(Self.prefixes.contains(where: key.hasPrefix), "\(key)")
            }
        }
    }

    @Test(arguments: languages) func pluralHasTextInEveryLanguage(language: String) throws {
        for count in [0, 1, 2, 3, 11, 100] {
            let text = try items(count, language)
            #expect(!text.isEmpty && !text.contains("%") && !text.contains("mobile."), "\(text)")
        }
    }

    @Test(arguments: [
        ("en", 1, "1 item"), ("en", 2, "2 items"),
        ("he", 1, "פריט אחד"), ("he", 2, "שני פריטים"), ("he", 3, "3 פריטים"),
        ("ar", 0, "لا عناصر"), ("ar", 1, "عنصر واحد"), ("ar", 2, "عنصران"),
        ("ar", 3, "3 عناصر"), ("ar", 11, "11 عنصرًا"), ("ar", 100, "100 عنصر"),
    ])
    func pluralReadsAsInTheLanguage(language: String, count: Int, expected: String) throws {
        #expect(try items(count, language) == expected)
    }

    @Test(arguments: languages) func numberAndDateHaveTextInEveryLanguage(language: String) {
        #expect(!number(language).isEmpty && !date(language).isEmpty)
    }

    @Test(arguments: [
        ("en", "1,234", "January 1, 1970"),
        ("he", "1,234", "1 בינואר 1970"),
        ("ar", "1,234", "1 يناير، 1970"),
    ])
    func numberAndDateReadAsInTheLanguage(language: String, number: String, date: String) {
        #expect(self.number(language) == number)
        #expect(self.date(language) == date)
    }

    @Test func brandFontsLoad() throws {
        let files = try #require(Bundle.main.urls(forResourcesWithExtension: "ttf", subdirectory: nil))
        #expect(files.count == 10)
        for file in files {
            CTFontManagerRegisterFontsForURL(file as CFURL, .process, nil)
            // SkynetUI asks for a font by its file name.
            let name = file.deletingPathExtension().lastPathComponent
            #expect(UIFont(name: name, size: 12)?.fontName == name)
        }
    }

    @Test func everyFontIconAndLibraryHasItsLicense() {
        for name in ["Geist", "Heebo", "Onest", "Phosphor", "Sentry", "swift-cmark"] {
            #expect(Bundle.main.url(forResource: name, withExtension: "txt") != nil, "\(name)")
        }
    }

    private func locale(_ language: String) -> Locale {
        Locale(identifier: "\(language)@numbers=latn")
    }

    private func number(_ language: String) -> String {
        1234.formatted(.number.locale(locale(language)))
    }

    private func date(_ language: String) -> String {
        var style = Date.FormatStyle(date: .long, time: .omitted, locale: locale(language))
        style.timeZone = .gmt
        return Date(timeIntervalSince1970: 0).formatted(style)
    }

    private func items(_ count: Int, _ language: String) throws -> String {
        let path = try #require(Bundle.main.path(forResource: language, ofType: "lproj"))
        let bundle = try #require(Bundle(path: path))
        let template = bundle.localizedString(forKey: "mobile.common.items", value: nil, table: nil)
        return String(format: template, locale: locale(language), count)
    }
}
