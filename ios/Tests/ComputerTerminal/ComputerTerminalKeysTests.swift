import Testing

@testable import Skynet

@Suite struct ComputerTerminalKeysTests {
    private func text(_ key: ComputerTerminalKey, control: Bool = false, application: Bool = false) -> String {
        String(decoding: key.bytes(isControlOn: control, usesApplicationCursor: application), as: UTF8.self)
    }

    @Test func theRowHasEachKeyOfTheIssue() {
        #expect(ComputerTerminalKey.allCases.map(\.label) == ["esc", "tab", "ctrl", "←", "↓", "↑", "→", "|", "/", "-", "~"])
    }

    @Test func escapeTabAndSigns() {
        #expect(text(.escape) == "\u{1B}" && text(.tab) == "\t" && text(.control) == "")
        #expect(text(.pipe) == "|" && text(.slash) == "/" && text(.dash) == "-" && text(.tilde) == "~")
    }

    @Test func arrowsFollowTheCursorMode() {
        let arrows: [ComputerTerminalKey] = [.up, .down, .right, .left]
        #expect(arrows.map { text($0) } == ["\u{1B}[A", "\u{1B}[B", "\u{1B}[C", "\u{1B}[D"])
        #expect(arrows.map { text($0, application: true) } == ["\u{1B}OA", "\u{1B}OB", "\u{1B}OC", "\u{1B}OD"])
    }

    @Test func arrowsWithControlHaveOneFormInBothModes() {
        #expect(text(.left, control: true) == "\u{1B}[1;5D")
        #expect(text(.right, control: true, application: true) == "\u{1B}[1;5C")
    }

    @Test func signsWithControl() {
        #expect(ComputerTerminalKey.pipe.bytes(isControlOn: true, usesApplicationCursor: false) == [0x1C])
        #expect(ComputerTerminalKey.slash.bytes(isControlOn: true, usesApplicationCursor: false) == [0x1F])
        #expect(ComputerTerminalKey.tilde.bytes(isControlOn: true, usesApplicationCursor: false) == [0x1E])
        #expect(text(.dash, control: true) == "-")
    }

    @Test(arguments: [
        ("a", 1), ("c", 3), ("C", 3), ("z", 26), ("@", 0), (" ", 0), ("[", 27), ("\\", 28), ("]", 29), ("^", 30), ("_", 31),
        ("?", 127),
    ])
    func controlChangesOneLetter(letter: String, byte: UInt8) {
        #expect(ComputerTerminalKey.withControl(Array(letter.utf8)) == [byte])
    }

    @Test(arguments: ["", "1", "ש", "abc", "\r", "\u{1B}[A"])
    func controlLeavesOtherInput(input: String) {
        #expect(ComputerTerminalKey.withControl(Array(input.utf8)) == Array(input.utf8))
    }
}

@Suite struct ComputerTerminalPasteTests {
    private func sent(_ text: String, bracketed: Bool = false) -> String {
        String(decoding: ComputerTerminalPaste(text).bytes(isBracketed: bracketed), as: UTF8.self)
    }

    @Test func aLineGoesOutAsItIs() {
        #expect(!ComputerTerminalPaste("git status\t--short שלום").needsQuestion)
        #expect(sent("git status שלום") == "git status שלום")
    }

    @Test(arguments: ["a\nb", "a\r\nb", "a\rb", "rm -rf .\n"])
    func eachLineEndAsks(text: String) {
        #expect(ComputerTerminalPaste(text).needsQuestion)
    }

    @Test func eachLineEndGoesOutAsReturn() {
        #expect(sent("a\r\nb\nc\rd") == "a\rb\rc\rd")
    }

    @Test func hiddenCharactersAskAndShow() {
        let paste = ComputerTerminalPaste("echo a\u{202E}b\nls\u{200B}")
        #expect(paste.needsQuestion && !paste.hasControls)
        #expect(paste.shownText.contains("⟨U+202E⟩") && paste.shownText.contains("⟨U+200B⟩"))
        #expect(paste.shownText.contains("↵\n"))
        #expect(ComputerTerminalPaste("echo\u{2028}ls").needsQuestion)
    }

    @Test func controlCharactersShowAndDoNotGoOut() {
        let paste = ComputerTerminalPaste("a\u{03}b\u{1B}[201~c\u{9B}d")
        #expect(paste.needsQuestion && paste.hasControls)
        #expect(paste.shownText.contains("⟨U+0003⟩") && paste.shownText.contains("⟨U+001B⟩"))
        #expect(sent("a\u{03}b\u{1B}[201~c\u{9B}d", bracketed: true) == "\u{1B}[200~ab[201~cd\u{1B}[201~")
    }

    @Test func aPasteCannotCloseTheBracketsWithAPartInAPart() {
        let text = sent("\u{1B}[20\u{1B}[201~1~rm", bracketed: true)
        #expect(text.dropFirst(6).dropLast(6).contains("\u{1B}") == false)
    }

    @Test func nothingLeftSendsNothing() {
        #expect(sent("", bracketed: true) == "" && sent("\u{03}", bracketed: true) == "")
    }
}

@Suite struct ComputerTerminalInputTests {
    /// Cuts a paste of three parts while part `number` is on its way.
    private func pasteEnd(part number: Int, _ arrival: ComputerTerminalInput.Arrival) -> ComputerTerminalInput.PasteEnd? {
        var input = ComputerTerminalInput()
        input.add(ComputerTerminalPaste(String(repeating: "a", count: 40_000)).bytes(isBracketed: true), isBracketedPaste: true)
        for _ in 1..<number {
            _ = input.takePart()
            input.partEnded(.yes)
        }
        _ = input.takePart()
        input.drop()
        input.partEnded(arrival)
        return input.pasteEnd
    }

    @Test func theEndDependsOnWhatArrived() {
        #expect(pasteEnd(part: 1, .yes) == .isOpen && pasteEnd(part: 1, .no) == nil && pasteEnd(part: 1, .unknown) == .canBeOpen)
        #expect(pasteEnd(part: 2, .yes) == .isOpen && pasteEnd(part: 2, .no) == .isOpen && pasteEnd(part: 2, .unknown) == .isOpen)
        #expect(pasteEnd(part: 3, .yes) == nil && pasteEnd(part: 3, .no) == .isOpen && pasteEnd(part: 3, .unknown) == .canBeOpen)
    }

    @Test func aMarkThatIsCutBetweenTwoPartsIsNotSure() {
        var input = ComputerTerminalInput()
        input.add([UInt8](repeating: 0x61, count: ComputerTerminalInput.maxPartBytes - 3))
        input.add(ComputerTerminalPaste("ls").bytes(isBracketed: true), isBracketedPaste: true)
        _ = input.takePart()
        input.partEnded(.yes)
        _ = input.takePart()
        input.drop()
        input.partEnded(.no)
        #expect(input.pasteEnd == .canBeOpen)
    }
}
