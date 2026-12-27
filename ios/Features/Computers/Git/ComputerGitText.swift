import Foundation

/// Makes a text of the computer safe to show.
enum ComputerGitText {
    /// A branch, a path or an address: always left to right, with a mark for each hidden character.
    static func code(_ text: String) -> String { "\u{2066}" + marked(text) { isHidden($0) } + "\u{2069}" }

    /// A name or a title, with the direction of its own first letter.
    /// The joiners stay, because Persian words and emoji need them.
    static func name(_ text: String) -> String {
        "\u{2068}" + marked(text) { isHidden($0) && !isJoiner($0) } + "\u{2069}"
    }

    /// The direction of the first letter that has one. `nil` when no letter has one.
    static func isRightToLeft(_ text: String) -> Bool? {
        for scalar in text.unicodeScalars where scalar.properties.isAlphabetic {
            switch scalar.value {
            case 0x0590...0x08FF, 0xFB1D...0xFDFF, 0xFE70...0xFEFF, 0x10800...0x10FFF, 0x1E800...0x1EFFF: return true
            default: return false
            }
        }
        return nil
    }

    private static func marked(_ text: String, isMarked: (Unicode.Scalar) -> Bool) -> String {
        var result = String.UnicodeScalarView()
        for scalar in text.unicodeScalars { result.append(isMarked(scalar) ? "\u{FFFD}" : scalar) }
        return String(result)
    }

    private static func isHidden(_ scalar: Unicode.Scalar) -> Bool {
        // The blank Braille cell looks like a space, but Unicode calls it a symbol.
        if scalar.properties.isDefaultIgnorableCodePoint || scalar.value == 0x2800 { return true }
        switch scalar.properties.generalCategory {
        case .control, .format, .lineSeparator, .paragraphSeparator: return true
        case .spaceSeparator: return scalar != " "
        default: return false
        }
    }

    private static func isJoiner(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.value {
        case 0x200C, 0x200D, 0xFE00...0xFE0F: true
        default: false
        }
    }
}
