import SkynetCore
import Testing

@testable import Skynet

struct ComputerTextTests {
    private func approval(_ command: String?) -> ComputerChatApproval {
        ComputerChatApproval(id: "a", turnID: "t", kind: .command, tool: "bash", command: command, folder: "web")
    }

    @Test(arguments: [
        // Direction.
        0x061C, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069,
        // No width.
        0x200B, 0x200C, 0x200D, 0x2060, 0x2063, 0xFEFF, 0x00AD, 0x034F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x180E,
        // Spaces that are not the usual one.
        0x00A0, 0x1680, 0x2000, 0x2003, 0x2009, 0x202F, 0x205F, 0x2800, 0x3000, 0x2028, 0x2029,
        // Control characters.
        0x00, 0x07, 0x08, 0x0B, 0x0D, 0x1B, 0x7F, 0x85, 0x9B,
        // Variation selectors and tags.
        0xFE00, 0xFE0F, 0xE0100, 0xE01EF, 0xE0001, 0xE0020, 0xE0041, 0xE007F,
        // Characters with no known shape.
        0xE000, 0xFFF9, 0x10FFFF,
    ] as [UInt32])
    func aHiddenCharacterShowsItsMark(_ value: UInt32) throws {
        let scalar = try #require(Unicode.Scalar(value))
        let command = "rm " + String(scalar) + "x"
        let code = String(value, radix: 16, uppercase: true)
        let mark = "⟨U+" + String(repeating: "0", count: max(0, 4 - code.count)) + code + "⟩"
        #expect(ComputerText.command(command) == "\u{2066}rm \(mark)x\u{2069}")
        #expect(ComputerText.path(command) == "\u{2066}rm \(mark)x\u{2069}")
        let isJoiner = [0x200C, 0x200D, 0xFE00, 0xFE0F].contains(value)
        #expect(ComputerText.name(command) == "\u{2068}" + (isJoiner ? command : "rm \(mark)x") + "\u{2069}")
        #expect(ComputerText.hasMarks(command))
        #expect(approval(command).shownCommand?.contains(mark) == true)
    }

    @Test(arguments: ["git commit -m \"fix: a ‘b’ → c\"", "echo é 漢字 ñ ± 🙂", "", "a  b"])
    func aNormalTextHasNoMark(_ command: String) {
        #expect(ComputerText.command(command) == "\u{2066}\(command)\u{2069}")
        #expect(!ComputerText.hasMarks(command))
    }

    @Test func eachLineAndEachTabIsVisible() {
        let shown = "\u{2066}a\u{2069}↵\n\u{2066}⇥\tb⟨U+000D⟩\u{2069}↵\n\u{2066}\u{2069}"
        #expect(ComputerText.command("a\n\tb\r\n") == shown)
        #expect(!ComputerText.hasMarks("a\n\tb"))
        #expect(ComputerText.path("a\n\tb") == "\u{2066}a⟨U+000A⟩⟨U+0009⟩b\u{2069}")
    }

    @Test func onlyASentenceKeepsItsLines() {
        #expect(ComputerText.sentence("a\n\tb\r\u{200D}") == "\u{2068}a\n\tb⟨U+000D⟩\u{200D}\u{2069}")
        #expect(ComputerText.name("a\n\tb") == "\u{2068}a⟨U+000A⟩⟨U+0009⟩b\u{2069}")
    }

    @Test(arguments: [
        ("a\n\tb \u{200C}❤\u{FE0F}", false), ("a\u{202E}b", true), ("a\r\n", true), ("", false),
    ])
    func theWarningIsOnlyForACodeOnTheCard(_ text: String, _ isWarned: Bool) {
        func card(detail: String = "", choices: [String] = []) -> ComputerChatApproval {
            ComputerChatApproval(
                id: "a", turnID: "t", kind: .command, tool: "bash", command: "ls", folder: "web", detail: detail,
                choices: choices)
        }
        #expect(card(detail: text).hasHiddenCharacters == isWarned)
        #expect(ComputerText.sentence(text).contains("⟨U+") == isWarned)
        #expect(card(choices: ["Allow", text]).hasHiddenCharacters == ComputerText.name(text).contains("⟨U+"))
    }

    @Test func theChoicesCountForTheSizeOfARequest() {
        let limit = ComputerChatApproval.maxShownBytes
        let large = ComputerChatApproval(
            id: "a", turnID: "t", kind: .command, tool: "bash", command: "ls", folder: "web",
            choices: [String(repeating: "a", count: limit)])
        #expect(large.shownCommand == nil)
    }

    @Test func hebrewWordsKeepTheOrderOfTheCommand() {
        #expect(
            ComputerText.command("cp א1 ב/ג")
                == "\u{2066}cp \u{2068}א\u{2069}1 \u{2068}ב\u{2069}/\u{2068}ג\u{2069}\u{2069}")
        #expect(ComputerText.path("src/שלום.md") == "\u{2066}src/\u{2068}שלום\u{2069}.md\u{2069}")
        #expect(ComputerText.name("בדיקות") == "\u{2068}בדיקות\u{2069}")
    }

    @Test func aRequestThatIsTooLargeHasNoText() {
        let limit = ComputerChatApproval.maxShownBytes
        #expect(approval(nil).shownCommand == nil)
        #expect(approval(String(repeating: "a", count: limit)).shownCommand == nil)
        #expect(approval(String(repeating: "\u{200B}", count: limit / 9)).shownCommand == nil)
        #expect(approval(String(repeating: "a", count: limit - 6)).shownCommand?.count == limit - 4)
    }
}
