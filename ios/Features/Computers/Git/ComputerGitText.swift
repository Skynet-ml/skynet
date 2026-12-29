import Foundation

/// The direction of a message that the person or a chat wrote, and the text that the computer takes.
enum ComputerGitText {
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

    /// Why the computer would refuse the text. The limits are in `backend/core/local/git_actions.py`.
    /// It counts code points, and not the letters on the screen.
    static func problem(
        in text: String, limit: Int, tooLong: ComputerGitProblem, isOneLine: Bool = false
    ) -> ComputerGitProblem? {
        let scalars = text.replacingOccurrences(of: "\r\n", with: "\n").unicodeScalars
        let allowed: Set<Unicode.Scalar> = isOneLine ? [] : ["\n", "\t"]
        if scalars.contains(where: { $0.properties.generalCategory == .control && !allowed.contains($0) }) {
            return isOneLine ? .badTitle : .badText
        }
        return scalars.count > limit ? tooLong : nil
    }
}
