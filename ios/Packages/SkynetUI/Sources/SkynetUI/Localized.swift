import Foundation

/// Reads the texts that `scripts/generate_i18n.py` puts in the String Catalog of the app.
public enum Localized {
    /// The locale for texts, numbers and dates. As on the web, digits are always 0 to 9.
    public static var locale: Locale { westernDigits(.current) }

    /// Returns a text of the app in the current language.
    ///
    /// - Parameters:
    ///   - key: A catalog key, such as `mobile.common.close`.
    ///   - arguments: Values in the order that the comment of the key gives. Pass `Int` for an integer.
    public static func text(_ key: String, _ arguments: any CVarArg...) -> String {
        let template = Bundle.main.localizedString(forKey: key, value: nil, table: nil)
        return format(template, arguments, locale: locale)
    }

    /// Fills a text. A text without arguments is not a format, so its `%` stays.
    static func format(_ template: String, _ arguments: [any CVarArg], locale: Locale) -> String {
        guard !arguments.isEmpty else { return template }
        let isolated = arguments.map { argument -> any CVarArg in
            guard let text = argument as? String else { return argument }
            return isolate(text, in: locale)
        }
        return String(format: template, locale: locale, arguments: isolated)
    }

    /// Keeps a value such as `main.py` in its own order inside right-to-left text.
    static func isolate(_ value: String, in locale: Locale) -> String {
        guard locale.language.characterDirection == .rightToLeft else { return value }
        return "\u{2068}\(value)\u{2069}"
    }

    static func westernDigits(_ locale: Locale) -> Locale {
        var components = Locale.Components(locale: locale)
        components.numberingSystem = Locale.NumberingSystem("latn")
        return Locale(components: components)
    }
}
