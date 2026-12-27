import Testing
@testable import SkynetUI

@Suite struct TextDirectionTests {
    @Test(arguments: [
        ("Hello שלום", TextDirection.leftToRight), ("שלום hello", .rightToLeft), ("12. (שלום)", .rightToLeft),
        ("مرحبا", .rightToLeft), ("été", .leftToRight), ("\u{200F}a", .rightToLeft), ("日本", .leftToRight),
    ])
    func followsTheFirstLetter(text: String, direction: TextDirection) {
        #expect(TextDirection.firstStrong(in: text) == direction)
    }

    @Test(arguments: ["", "123 – 45%", "👍", "٣"])
    func hasNoneWithoutLetters(text: String) {
        #expect(TextDirection.firstStrong(in: text) == nil)
    }

    @Test func eachParagraphHasItsDirection() {
        let blocks = MarkdownDocument("Hello שלום\n\n`main` הוא הענף\n\n## כותרת\n\n`main`\n\n| שם | a |\n|-|-|").blocks
        #expect(blocks.compactMap(\.inline?.direction) == [.leftToRight, .rightToLeft, .rightToLeft, .leftToRight])
        guard case .table(let table)? = blocks.last?.content else { return #expect(Bool(false)) }
        #expect(table.direction == .rightToLeft)
    }

    @Test func paragraphForTheScreenKeepsItsDirection() {
        func shown(_ text: String) -> String {
            MarkdownDocument(text).blocks[0].inline!.displayRuns.map(\.text).joined()
        }
        #expect(shown("`a.b()` main") == "a.b() main")
        #expect(shown("שלום `a.b()`") == "שלום \u{2066}a.b()\u{2069}")
        #expect(shown("`a.b()` הוא") == "\u{200F}\u{2066}a.b()\u{2069} הוא")
        #expect(shown("`שם` name") == "\u{200E}\u{2066}שם\u{2069} name")
    }

    @Test func codeLineStartsAtTheLeft() {
        #expect(TextDirection.leftToRight("a\n# שלום\nx = 1") == "a\n\u{200E}# שלום\nx = 1")
        #expect(TextDirection.leftToRight("a // é") == "a // é")
    }

    @Test func itemAndQuoteTakeTheDirectionOfTheirText() {
        let blocks = MarkdownDocument("- `x`\n\n  שלום\n\n> text\n\n```\nשלום\n```").blocks
        #expect(blocks.map(\.strongDirection) == [.rightToLeft, .leftToRight, nil])
    }

    @Test func columnKeepsItsSide() {
        func sides(_ text: String) -> [MarkdownTable.Side] {
            guard case .table(let table)? = MarkdownDocument(text).blocks.first?.content else { return [] }
            return [0, 1, 2, 3].map(table.side)
        }
        #expect(sides("|a|b|c|d|\n|-|:-|:-:|-:|") == [.left, .left, .center, .right])
        #expect(sides("|א|b|c|d|\n|-|:-|:-:|-:|") == [.right, .left, .center, .right])
    }
}
