/// Makes a text of the computer safe to show.
///
/// A hidden character, or one that changes the text direction, can make a text look like another
/// text. It shows as a mark with its code: `⟨U+202E⟩`.
enum ComputerText {
    /// A path, always left to right.
    static func path(_ text: String) -> String { leftToRight(marked(text)) }

    /// A name on one line, with the direction of its own first letter. The joiners and the
    /// variation selectors stay, because Persian words and emoji need them.
    static func name(_ text: String) -> String { "\u{2068}" + marked(text, isMarked: isHiddenInName) + "\u{2069}" }

    /// A text that can have more lines. It is a name that keeps its line breaks and its tabs.
    static func sentence(_ text: String) -> String {
        "\u{2068}" + marked(text, isMarked: isHiddenInSentence) + "\u{2069}"
    }

    /// A command, always left to right. Each line has its own mark at the end, so that a wrapped
    /// line does not look like a second command.
    static func command(_ text: String) -> String {
        text.unicodeScalars.split(separator: "\n", omittingEmptySubsequences: false)
            .map { line in
                leftToRight(
                    line.split(separator: "\t", omittingEmptySubsequences: false)
                        .map { marked(String($0)) }.joined(separator: "⇥\t"))
            }
            .joined(separator: "↵\n")
    }

    /// True when a command has a character that shows as a code.
    static func hasMarks(_ command: String) -> Bool {
        command.unicodeScalars.contains { $0 != "\n" && $0 != "\t" && isHidden($0) }
    }

    /// True when a name has a character that shows as a code.
    static func hasMarks(name: String) -> Bool { name.unicodeScalars.contains(where: isHiddenInName) }

    /// True when a sentence has a character that shows as a code.
    static func hasMarks(sentence: String) -> Bool { sentence.unicodeScalars.contains(where: isHiddenInSentence) }

    private static func isHiddenInName(_ scalar: Unicode.Scalar) -> Bool { isHidden(scalar) && !isJoiner(scalar) }

    private static func isHiddenInSentence(_ scalar: Unicode.Scalar) -> Bool {
        scalar != "\n" && scalar != "\t" && isHiddenInName(scalar)
    }

    private static func marked(
        _ text: String, isMarked: (Unicode.Scalar) -> Bool = isHidden
    ) -> String {
        var result = String.UnicodeScalarView()
        for scalar in text.unicodeScalars {
            if isMarked(scalar) {
                let code = String(scalar.value, radix: 16, uppercase: true)
                let zeros = String(repeating: "0", count: max(0, 4 - code.count))
                result.append(contentsOf: "⟨U+\(zeros)\(code)⟩".unicodeScalars)
            } else {
                result.append(scalar)
            }
        }
        return String(result)
    }

    private static func isHidden(_ scalar: Unicode.Scalar) -> Bool {
        if scalar == " " { return false }
        let properties = scalar.properties
        switch properties.generalCategory {
        case .control, .format, .spaceSeparator, .lineSeparator, .paragraphSeparator, .surrogate, .privateUse,
            .unassigned:
            return true
        default:
            // The braille blank looks like a space, but it is a symbol.
            return properties.isDefaultIgnorableCodePoint || properties.isVariationSelector || scalar.value == 0x2800
        }
    }

    private static func isJoiner(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.value {
        case 0x200C, 0x200D, 0xFE00...0xFE0F: true
        default: false
        }
    }

    /// Keeps the order of the characters from left to right. Each Hebrew or Arabic word is alone in
    /// its direction, because two of them would change places with the text between them.
    private static func leftToRight(_ text: String) -> String {
        var result = String.UnicodeScalarView("\u{2066}".unicodeScalars)
        var isInWord = false
        for scalar in text.unicodeScalars {
            let isRightToLeft = isRightToLeft(scalar)
            if isRightToLeft != isInWord { result.append(isRightToLeft ? "\u{2068}" : "\u{2069}") }
            isInWord = isRightToLeft
            result.append(scalar)
        }
        if isInWord { result.append("\u{2069}") }
        result.append("\u{2069}")
        return String(result)
    }

    private static func isRightToLeft(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.value {
        case 0x0590...0x08FF, 0xFB1D...0xFDFF, 0xFE70...0xFEFF, 0x10800...0x10FFF, 0x1E800...0x1EFFF: true
        default: false
        }
    }
}
