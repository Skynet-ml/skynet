/// Text from the clipboard, before it goes to the computer.
struct ComputerTerminalPaste: Equatable {
    /// The full text, with one form of line end.
    let text: String

    init(_ text: String) {
        self.text = text.replacing("\r\n", with: "\n").replacing("\r", with: "\n")
    }

    /// A line end can run a command at once, and a hidden character can change what a command does.
    var needsQuestion: Bool { text.unicodeScalars.contains("\n") || ComputerText.hasMarks(text) }

    /// True when the text has characters that do not go to the computer.
    var hasControls: Bool { text.unicodeScalars.contains(where: Self.isControl) }

    /// What the question shows: every character of the text, also the hidden ones.
    var shownText: String { ComputerText.command(text) }

    /// Without the control characters, the text cannot close the paste early or send a key.
    func bytes(isBracketed: Bool) -> [UInt8] {
        var kept = String.UnicodeScalarView()
        for scalar in text.unicodeScalars where !Self.isControl(scalar) { kept.append(scalar == "\n" ? "\r" : scalar) }
        guard !kept.isEmpty else { return [] }
        let text = String(kept)
        return Array((isBracketed ? "\u{1B}[200~\(text)\u{1B}[201~" : text).utf8)
    }

    private static func isControl(_ scalar: Unicode.Scalar) -> Bool {
        scalar != "\n" && scalar != "\t" && scalar.properties.generalCategory == .control
    }
}
