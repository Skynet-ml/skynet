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
}
