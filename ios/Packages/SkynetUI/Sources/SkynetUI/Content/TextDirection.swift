/// The base direction of one paragraph. Code has no direction: it is always left to right.
public enum TextDirection: Equatable, Sendable {
    case leftToRight, rightToLeft

    /// The direction of the first letter that has one, as `dir="auto"` finds it on the web.
    public static func firstStrong(in text: String) -> TextDirection? {
        for scalar in text.unicodeScalars {
            switch scalar.value {
            case 0x200F, 0x061C: return .rightToLeft
            case 0x200E: return .leftToRight
            case 0..<0x41: continue
            // Hebrew, Arabic and the other scripts that Unicode reserves these ranges for.
            case 0x0590...0x08FF, 0xFB1D...0xFDFF, 0xFE70...0xFEFE, 0x10800...0x10FFF, 0x1E800...0x1EFFF:
                if scalar.properties.isAlphabetic, scalar.properties.generalCategory != .nonspacingMark {
                    return .rightToLeft
                }
            default:
                if scalar.properties.isAlphabetic { return .leftToRight }
            }
        }
        return nil
    }

    /// Makes each line of a code text start at the left, also when its first letter is Hebrew.
    ///
    /// iOS 18 has no API for the direction of a text, so an invisible mark sets it. Only for the screen.
    static func leftToRight(_ code: String) -> String {
        guard code.utf8.contains(where: { $0 >= 0xD6 }) else { return code }
        return code.split(separator: "\n", omittingEmptySubsequences: false)
            .map { firstStrong(in: String($0)) == .rightToLeft ? "\u{200E}\($0)" : String($0) }
            .joined(separator: "\n")
    }
}
