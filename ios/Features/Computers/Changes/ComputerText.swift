import Foundation

/// Makes a text of the computer safe to stand in other text.
///
/// A character that changes the text direction can make a name look like another name, so it shows as a mark.
enum ComputerText {
    /// A path, always left to right.
    static func path(_ text: String) -> String { "\u{2066}" + marked(text) + "\u{2069}" }

    /// A name, with the direction of its own first letter.
    static func name(_ text: String) -> String { "\u{2068}" + marked(text) + "\u{2069}" }

    private static func marked(_ text: String) -> String {
        var result = String.UnicodeScalarView()
        for scalar in text.unicodeScalars {
            let isHidden =
                switch scalar.value {
                case 0x00..<0x20, 0x7F..<0xA0, 0x061C, 0x200B, 0x200E, 0x200F, 0x2028...0x202E, 0x2060...0x206F, 0xFEFF:
                    true
                default: false
                }
            result.append(isHidden ? "\u{FFFD}" : scalar)
        }
        return String(result)
    }
}
