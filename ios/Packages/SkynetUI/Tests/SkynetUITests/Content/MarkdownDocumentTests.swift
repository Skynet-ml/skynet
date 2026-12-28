import Foundation
import Testing
@testable import SkynetUI

@Suite struct MarkdownDocumentTests {
    /// Each kind of block and the ways that models write them.
    static let sample = """
        # Run **result** for `main`

        First line with *italic*, ~~old~~ and [docs](https://example.com/a_(b)?x=1).
        Second line: \\(a_1 + b\\) and https://example.com/bare.
        - one
        - two **bold
          text**
          1. nested `code`
          2. other

             ```python
             def f():

                 return "$$ x $$ ]: y"
             ```
        - [x] done
        - [ ] open

        3. three
        3. four

        זהו טקסט בעברית, עם `code` ומספר 7.

        > quote with 👩‍👩‍👧 emoji
        > - item
        >
        > end

        | Name | Score |
        | :--- | ----: |
        | a \\| b | **1** |
        | short |

        $$
        \\int_0^1 x_1 dx
        $$

        \\[ E = mc^2 \\]

        ```mermaid
        graph TD
          A --> B

        ~~~
        ```
        ***
        ![A chart](https://example.com/c.png) ![](https://example.com/d.png)

        [1]: https://example.com/reference
        <details>raw</details>

            indented

            code

        Title
        ---
        ~~~js
        let open = `x
        """

    @Test func readsEachBlockOfTheSample() {
        let blocks = MarkdownDocument(Self.sample).blocks
        #expect(blocks.map(outline) == [
            "h1", "p", "-(p)", "-(p 1.(p) 2.(p code:python))", "[x](p)", "[ ](p)", "3.(p)", "4.(p)", "p", ">(p -(p) p)",
            "table", "math", "math", "code:mermaid", "rule", "p", "p", "p", "code:", "h2", "code:js",
        ])
    }

    @Test func cutAtEachCharacterGivesTheSameBlocks() {
        let whole = MarkdownDocument(Self.sample).blocks
        var end = Self.sample.startIndex
        var stream = MarkdownDocument()
        while end < Self.sample.endIndex {
            let start = end
            end = Self.sample.index(after: end)
            stream.append(String(Self.sample[start..<end]))
            // The text can stop here, and it can continue after that.
            var stopped = stream
            stopped.finish()
            #expect(stopped.blocks == MarkdownDocument(String(Self.sample[..<end])).blocks)
        }
        stream.finish()
        #expect(stream.blocks == whole)
    }

    @Test func randomTextAndCutsGiveTheSameBlocks() {
        let parts = [
            "- ", "* ", "1. ", "7) ", "> ", "# ", "```", "~~~\n", "`", "**", "*", "[", "](", ")", "https://a.b", "|", "|-|-|\n",
            "| a | b |\n", "\n", "\n\n", "\r\n", "\r", "    ", "  ", "\t", "$$", "\\[", "\\]", "\\(", "\\)", "\\", "<div>", "---\n",
            "===\n", "word", "שלום", "🎉", ": ", "!", "~~", "&amp;", String(decoding: MarkdownSource.mathStart, as: UTF8.self), "\0", "2", "_",
        ]
        var random = SeededRandom(state: 1743)
        for _ in 0..<1000 {
            let pieces = (0..<Int.random(in: 1...40, using: &random)).map { _ in parts.randomElement(using: &random)! }
            let text = pieces.joined()
            var stream = MarkdownDocument()
            for piece in pieces { stream.append(piece) }
            stream.finish()
            #expect(stream.blocks == MarkdownDocument(text).blocks, "\(text.debugDescription)")
            #expect(Set(stream.blocks.map(\.id)).count == stream.blocks.count)
        }
    }

    /// The cuts between the segments give the blocks that cmark finds in the whole text.
    @Test func segmentsGiveTheBlocksOfTheWholeText() {
        let lines = [
            "- item", "  more", "  - inner", "    deep", "1. one", "2. two", "   three", "* star", "text", "**bold**", "# title", "> quote",
            "> - in", "***", "", "", "", "| a | b |", "|---|---|", "---", "    indented", "~~~", "- [ ] task", "      ---", "  ~~~",
            "- ", "1.", "> ", "> ~~~", "- ```", "===", "  ---",
        ]
        var random = SeededRandom(state: Self.fuzzSeed &+ 11)
        for _ in 0..<Self.fuzzCount * 5 {
            let text = (0..<Int.random(in: 1...12, using: &random)).map { _ in lines.randomElement(using: &random)! }
                .joined(separator: "\n")
            let whole = MarkdownParser.contents(of: Array(text.utf8)[...], firstNumber: nil, isStreaming: false)
            let blocks = MarkdownDocument(text).blocks
            if blocks.map(\.content) == whole { continue }
            // An item or indented code can have two parts, when only cmark knows that it starts there.
            #expect(flow(blocks) == flow(whole.map { MarkdownBlock(id: 0, content: $0) }), "\(text)")
        }
    }

    /// The size limits must cut at the same places, also inside a line.
    @Test(arguments: [
        String(repeating: "אב👩‍👩‍👧 *c* ", count: 6000), "- a\n" + String(repeating: "  שלום `b`\n\n", count: 5000),
        "```\n" + String(repeating: "é", count: 60_000) + "```\n```\nend",
        "|a|b|\n|-|-|\n" + String(repeating: "| x | *y* |\n", count: 900), String(repeating: "> q\r\n", count: 9000),
    ])
    func longTextAndCutsGiveTheSameBlocks(text: String) {
        var random = SeededRandom(state: 9)
        var stream = MarkdownDocument()
        var rest = Substring(text)
        while !rest.isEmpty {
            let size = Int.random(in: 1...2000, using: &random)
            stream.append(String(rest.prefix(size)))
            rest = rest.dropFirst(size)
        }
        stream.finish()
        #expect(stream.blocks == MarkdownDocument(text).blocks)
    }

    @Test func blockKeepsItsKindWhileItGrows() {
        // The line below a title is the only one that changes the kind of the block before it.
        let text = Self.sample.replacingOccurrences(of: "Title\n---\n", with: "")
        var stream = MarkdownDocument()
        var kinds: [Int: Set<String>] = [:]
        for character in text {
            stream.append(String(character))
            for block in stream.blocks { kinds[block.id, default: []].insert(String(outline(block).prefix { $0 != "(" })) }
        }
        // The language of a fence grows with its first line.
        #expect(kinds.values.filter { $0.count > 1 && !$0.allSatisfy { $0.hasPrefix("code:") } } == [])
    }

    @Test func identifiersStayWhileTheTextGrows() {
        var stream = MarkdownDocument()
        var before: [MarkdownBlock] = []
        for character in Self.sample {
            stream.append(String(character))
            // A block can change only at the end, so each earlier id stays at its place.
            for (old, new) in zip(before.dropLast(), stream.blocks) { #expect(old.id == new.id) }
            before = stream.blocks
        }
    }

    @Test func appendChangesOnlyTheLastSection() {
        var stream = MarkdownDocument(String(repeating: "word\n\n", count: 100))
        let before = stream.sections
        stream.append("- item")
        #expect(before.map(\.blocks.count) == [32, 32, 32, 4])
        #expect(stream.sections.map(\.blocks.count) == [32, 32, 32, 5])
        #expect(stream.sections.dropLast() == before.dropLast())
    }

    @Test(arguments: [
        ("Some **bold", "Some bold"), ("Some **bold*", "Some bold"), ("Some *", "Some "), ("Run `ma", "Run ma"),
        ("See [the docs](https://exa", "See the docs"), ("See ![a chart", "See a chart"), ("a **b `c", "a b c"),
        ("Items:\n-", "Items:"), ("Text\n``", "Text"), ("2 * x", "2 * x"),
    ])
    func openSyntaxAtTheEndDoesNotShow(text: String, shown: String) {
        var stream = MarkdownDocument()
        stream.append(text)
        #expect(stream.blocks.count == 1)
        #expect(stream.blocks.first?.inline?.text.trimmingCharacters(in: .whitespaces) == shown.trimmingCharacters(in: .whitespaces))
    }

    /// At each character, the screen shows the start of the final text in its final styles.
    @Test(arguments: [
        "see _note_ and _it_, not snake_case_name", "a __bold__ b", "a ***both*** b", "a **b *c* d** e", "a **b *c*** d", "***a** b* c",
        "a ~~old~~ b", "a **[link](https://a.b)** c", "**`code`** b", "a [label](https://a.b/c_(d)?x=1) b", "a [**bold** x](https://a.b) c",
        "[![alt](https://a.b/i.png)](https://a.b) c", "wow ![alt](https://a.b/i.png) b", "a <https://a.b/c_d> b", "a <me@a.b> c",
        "R&amp;D &copy; 2026 &#8212; AT&T x", "a \\*b\\* c", "a \\(x_1 + y\\) b", "a $$x_1$$ b", "costs $5 or $6 now", "x \\[y\\] z",
        "go to https://a.b/_x/y_z now", "f(\\*args) and a*(b+c) d", "a `x *y* _z_` b", "a `` `x` `` b", "- item\n  - **a** b\n  - _c_ d",
        "- text\n\n  | a | b |\n  |---|---|\n  | 1 | 2 |", "> | a | b |\n> |---|---|\n> | _c_ | d |", "> **a** b\n>\n> _c_ d",
        "# A **b** _c_", "- [ ] _a_ b", "“**a**” b", "**א _ב_** ג", "x<y and a < b",
        "2*3 is **6** d", "[1. a](https://a.b) c", "_https://a.b/_c_ d", "~~https://a.b/_~~ d", "**f(a*b)** c",
        "> ```\nThe \\(a*b*c\\) and **bold** x", "- ```\nThe \\(a*b*c\\) and **bold** x", "- a\n  > ~~~\n  **b** c",
        "- x\n  - <https://a.b> c", "- x\n  - &amp; c", "a\n-<https://a.b> c", "> a\n**b** c\n> _d_ e", "- a\n\n      x **y** z\n  **b** c",
        "| **a** | b |\n|---|---|\n| **c** | _d_ |\n| `e` | f", "text\n| a | b |\n|---|---|\n| **c** | d",
    ])
    func streamedTextNeverJumps(text: String) {
        expectNoJump(text)
    }

    /// The same rule for random text. No style is inside itself, because its marks would be ambiguous.
    @Test func randomStyledTextNeverJumps() {
        let words = [
            "word", "שלום", "snake_case", "a<b", "x&y", "(note)", "“q”", "1.", "c++", "$5", "`a_*b`", "&lt;", "\\*", "\\(x_1\\)", "wow!", "a:",
            "https://a.b/_c_d", "<https://a.b/_c>", "![i](https://a.b/_i_.png)", "[l](https://a.b/(c)_d)", "**ה**בית", "**f(a*b)**", "-", "'",
        ]
        var random = SeededRandom(state: 5)
        func text(_ marks: [String]) -> String {
            guard let mark = marks.randomElement(using: &random), Int.random(in: 0..<4, using: &random) > 0 else {
                // A link holds no link, and a `*` in a word is clear only outside `*` styles.
                let hasStar = marks.contains("*") && marks.contains("**")
                return words[..<(!marks.contains("[") ? 16 : hasStar ? 24 : 20)].randomElement(using: &random)!
            }
            let inner = (0..<Int.random(in: 1...3, using: &random)).map { _ in text(marks.filter { $0 != mark }) }
                .joined(separator: " ")
            // The marks of `***a** b*` have no clear order before their ends.
            if mark.hasPrefix("*") { return "\(mark)w \(inner) w\(mark)" }
            return mark == "[" ? "[\(inner)](https://a.b)" : mark + inner + mark
        }
        for _ in 0..<100 {
            expectNoJump((0..<3).map { _ in text(["*", "**", "_", "~~", "["]) }.joined(separator: " "))
        }
    }

    @Test func definitionAfterAFenceInAQuoteStaysText() {
        let blocks = MarkdownDocument("> ```\n[x]: https://a.b/c\n\n[x]").blocks
        #expect(characters(blocks).map { String($0.first!) }.joined() == "[x]: https://a.b/c[x]")
    }

    /// Lines in quotes and lists that open and close, with a formula in each text line.
    ///
    /// - Returns: The text, and the same text with a plain word for each formula.
    static func containerText(_ random: inout SeededRandom, lines count: ClosedRange<Int> = 2...7) -> (text: String, plain: String) {
        let prefixes = ["", "", "> ", "> ", "- ", "1. ", "  ", "   ", "    ", "> > ", "> - ", "- > ", "  - ", "  > ", ">", "      "]
        let lines = ["```", "```", "~~~", "~~~ py", "| a | b |", "|---|---|", "| @ | **c** |", "", "", "# @", "[x]: https://a.b", "$$", "@", "@ **b** c",
                     "@ _c_ `d` e", "**@ b** x", "[@](https://a.b) x", "<https://a.b> @", "&amp; @"]
        var text = "", plain = ""
        for number in 0..<Int.random(in: count, using: &random) {
            let line = prefixes.randomElement(using: &random)! + lines.randomElement(using: &random)!
            text += (number > 0 ? "\n" : "") + line.replacing("@", with: "\\(\(number)*b*\(number)\\)")
            plain += (number > 0 ? "\n" : "") + line.replacing("@", with: "F\(number)F")
        }
        return (text, plain)
    }

    /// The count of random texts. For a long run, set `CONTENT_FUZZ` and another `CONTENT_SEED`.
    private static let fuzzCount = Int(ProcessInfo.processInfo.environment["CONTENT_FUZZ"] ?? "") ?? 300
    private static let fuzzSeed = UInt64(ProcessInfo.processInfo.environment["CONTENT_SEED"] ?? "") ?? 1

    /// The formulas show where cmark has text, and code keeps their characters.
    @Test func sourceAndTreeAgreeAboutCode() {
        var random = SeededRandom(state: Self.fuzzSeed)
        for _ in 0..<Self.fuzzCount {
            let (text, plain) = Self.containerText(&random)
            // A formula between two `$$` or in a code span is no formula.
            let isInCodeSpan = characters(MarkdownDocument(plain).blocks).contains { $0.hasPrefix("F ") && $0.hasSuffix(" 8") }
            if hasOpenSyntax(plain) || text.contains("$$") || isInCodeSpan { continue }
            let expected = pieces(MarkdownDocument(plain).blocks).map { piece in
                var piece = piece
                for number in 0..<7 {
                    piece = piece.replacing("F\(number)F", with: piece.hasPrefix("code") ? "\\(\(number)*b*\(number)\\)" : "\(number)*b*\(number)")
                }
                return piece
            }
            #expect(pieces(MarkdownDocument(text).blocks) == expected, "\(text.debugDescription)")
        }
    }

    @Test func containersThatStreamGiveTheSameBlocksAndDoNotJump() {
        var random = SeededRandom(state: Self.fuzzSeed &+ 1000)
        for _ in 0..<Self.fuzzCount {
            let text = Self.containerText(&random).text
            var stream = MarkdownDocument()
            for character in text { stream.append(String(character)) }
            stream.finish()
            #expect(stream.blocks == MarkdownDocument(text).blocks, "\(text.debugDescription)")
            if !hasOpenSyntax(text) { expectNoJump(text) }
        }
    }

    /// Small limits, so that cuts come in each kind of block. They change no text, style, number or kind.
    @Test func smallSegmentsGiveTheBlocksOfTheWholeText() {
        var random = SeededRandom(state: Self.fuzzSeed &+ 2000)
        for _ in 0..<Self.fuzzCount {
            let text = (0..<Int.random(in: 1...4, using: &random)).map { _ in
                Self.containerText(&random, lines: 1...6).text.replacing("$$", with: "$") + "\n" + Self.longBlock(&random)
            }.joined(separator: "\n")
            let whole = MarkdownDocument(text).blocks
            if hasLongCodeSpan(whole) { continue }
            var limits = MarkdownLimits()
            limits.segmentBytes = [64, 120, 300].randomElement(using: &random)!
            limits.tableLines = 3
            limits.headerBytes = [10, 1024].randomElement(using: &random)!
            let parts = MarkdownDocument(text, limits: limits).blocks
            let (expected, found) = (flow(whole), flow(parts))
            if found != expected {
                let place = zip(found, expected).enumerated().first { $0.element.0 != $0.element.1 }?.offset ?? min(found.count, expected.count)
                Issue.record("\(limits.segmentBytes) \(text.debugDescription) at \(place): \(found.dropFirst(place).prefix(2)) and not \(expected.dropFirst(place).prefix(2))")
            }
            #expect(Set(parts.map(\.id)).count == parts.count, "\(text.debugDescription)")
            var stream = MarkdownDocument(limits: limits)
            for piece in text.split(separator: " ", omittingEmptySubsequences: false) { stream.append(piece + " ") }
            stream.finish()
            #expect(stream.blocks == MarkdownDocument(text + " ", limits: limits).blocks, "\(text.debugDescription)")
        }
    }

    /// A cut inside a line, also in the middle of a word.
    @Test func cutLinesKeepTheirTextAndContainer() {
        var random = SeededRandom(state: Self.fuzzSeed &+ 3000)
        for _ in 0..<Self.fuzzCount {
            var text = Self.containerText(&random, lines: 2...8).plain.filter { !"*`_|[]<>&$;:/.".contains($0) || $0 == ">" }
            text = text.replacing("F", with: "F" + String(repeating: "word ", count: Int.random(in: 0...12, using: &random)))
            var limits = MarkdownLimits()
            limits.lineBytes = 40
            limits.segmentBytes = 100
            let (found, expected) = (flow(MarkdownDocument(text, limits: limits).blocks), flow(MarkdownDocument(text).blocks))
            if found != expected {
                let place = zip(found, expected).enumerated().first { $0.element.0 != $0.element.1 }?.offset ?? min(found.count, expected.count)
                Issue.record("\(text.debugDescription) at \(place): \(found.dropFirst(place).prefix(2)) and not \(expected.dropFirst(place).prefix(2))")
            }
        }
    }

    /// The text of all blocks in their containers. The parts of one block are one again.
    /// A cut in a title of some lines makes a paragraph of the first part, so both are text here.
    private func flow(_ blocks: [MarkdownBlock]) -> [String] {
        var result: [String] = []
        func add(_ place: String, _ text: [String]) {
            let text = text.filter { !$0.allSatisfy(\.isWhitespace) && $0.first?.isWhitespace != true }.joined(separator: ",")
            if text.isEmpty, result.last?.hasPrefix(place + "\t") == true { return }
            if let last = result.last, last == place + "\t" { result[result.count - 1] += text } else if let last = result.last, last.hasPrefix(place + "\t") { result[result.count - 1] += "," + text } else { result.append(place + "\t" + text) }
        }
        func inline(_ text: InlineText) -> [String] {
            text.runs.flatMap { run in run.text.map { "\($0)\(run.style.rawValue)" } }
        }
        func read(_ blocks: [MarkdownBlock], in path: String) {
            for block in blocks {
                switch block.content {
                case .heading(_, let text): add(path + " text ", inline(text))
                case .paragraph(let text): add(path + " text ", inline(text))
                case .quote(let blocks): read(blocks, in: path + ">")
                case .code(let code): add(path + " code \(code.language) ", code.text.map(String.init))
                case .rule: result.append(path + " rule")
                case .listItem(let item):
                    if item.marker != .continued { result.append(path + " item \(outline(item.marker))") }
                    read(item.blocks, in: path + "-")
                case .table(let table):
                    if !table.isContinued { result.append(path + " header \(table.header.map(inline))") }
                    for row in table.rows { result.append(path + " row \(row.map(inline))") }
                }
            }
        }
        read(blocks, in: "")
        return result
    }

    /// A block of some lines in a container.
    private static func longBlock(_ random: inout SeededRandom) -> String {
        let (first, next) = [("", ""), ("> ", "> "), ("- ", "  "), ("7. ", "   "), ("> - ", ">   "), ("- a\n  > ", "  > "), ("  1)  ", "      ")]
            .randomElement(using: &random)!
        let count = Int.random(in: 1...9, using: &random)
        let lines: [String] = switch Int.random(in: 0..<6, using: &random) {
        case 0: ["| h | *i* |", "|--:|---|"] + (0..<count).map { "| \($0) | \\(a_\($0)\\) |" }
        case 1: ["```py"] + (0..<count).map { $0 % 4 == 3 ? "" : "x = \($0) # *a* | b" } + ["```", "after"]
        case 2: (0..<count).map { "text \($0) **bold** and _it_ [l](https://a.b)" }
        case 3: ["a", ""] + (0..<count).map { "    code \($0) *a*" } + ["", "b"]
        case 4: ["<div>"] + (0..<count).map { "<p a=\"*b*\">*\($0)*</p>" } + ["", "b"]
        default: (0..<count).flatMap { ["3. item \($0)", $0 % 2 == 0 ? "   more" : ""] }
        }
        return first + lines.joined(separator: "\n" + next)
    }

    /// Whether a code span can go over some lines. There is no good cut in it.
    private func hasLongCodeSpan(_ blocks: [MarkdownBlock]) -> Bool {
        pieces(blocks).contains { !$0.hasPrefix("code") && $0.contains("```") }
    }

    /// Whether the text has a code span, formula or table that starts and never ends. It shows as text only at the end.
    private func hasOpenSyntax(_ text: String) -> Bool {
        pieces(MarkdownDocument(text).blocks).contains { piece in
            !piece.hasPrefix("code") && ["```", "$$", "|", "---"].contains(where: piece.contains)
        }
    }

    /// The text of each paragraph and code block, with its kind.
    private func pieces(_ blocks: [MarkdownBlock]) -> [String] {
        blocks.flatMap { block -> [String] in
            switch block.content {
            case .heading(_, let text), .paragraph(let text): ["text \(text.text)"]
            case .listItem(let item): ["item"] + pieces(item.blocks)
            case .quote(let blocks): ["quote"] + pieces(blocks)
            case .table(let table): (table.header + table.rows.joined()).map { "cell \($0.text)" }
            case .code(let code): ["code \(code.text)"]
            case .rule: ["rule"]
            }
        }
    }

    private func expectNoJump(_ text: String) {
        let final = characters(MarkdownDocument(text).blocks)
        var stream = MarkdownDocument()
        var shown = ""
        for character in text {
            stream.append(String(character))
            shown.append(character)
            var now = characters(stream.blocks)
            while now.last?.first == " " { now.removeLast() }
            guard now == Array(final.prefix(now.count)) else {
                Issue.record("after \(shown.debugDescription) of \(text.debugDescription): \(now) and not \(final)")
                return
            }
        }
    }

    @Test func openStyleInAnItemDoesNotChangeTheNextItem() {
        var stream = MarkdownDocument()
        stream.append("- a\n  - 2 **b\n  - c")
        #expect(characters(stream.blocks).suffix(1) == ["c 0"])
    }

    @Test func tableDoesNotShowAsAParagraphFirst() {
        var stream = MarkdownDocument()
        for character in "Scores:\n\n| a | b |\n|---|---|\n| 1 | 2 |\n" {
            stream.append(String(character))
            #expect(stream.blocks.dropFirst().allSatisfy { outline($0) == "table" })
        }
        #expect(stream.blocks.count == 2)
    }

    @Test func fenceInAnOpenListKeepsItsText() {
        var stream = MarkdownDocument()
        stream.append("- a\n  ```sh\n  echo $$ `x` **y")
        guard case .listItem(let item) = stream.blocks[0].content, case .code(let code) = item.blocks[1].content else {
            Issue.record("no code")
            return
        }
        #expect(code.text == "echo $$ `x` **y")
    }

    @Test func formulaKeepsItsSource() {
        let blocks = MarkdownDocument("A \\(x_1 \\\\ y_1\\) b costs $5.\n\n$$a_1$$\n\n$$ is text\n\nend").blocks
        #expect(MarkdownDocument("> ```\nThe \\(a*b*c\\)").blocks.last?.inline?.runs.last?.style == [.code, .math])
        #expect(blocks[0].inline?.runs.map(\.text) == ["A ", "x_1 \\\\ y_1", " b costs $5."])
        #expect(blocks[0].inline?.runs[1].style == [.code, .math])
        guard case .code(let code) = blocks[1].content else { return #expect(Bool(false)) }
        #expect(code.isMath && code.text == "a_1")
        #expect(blocks.count == 4)
    }

    @Test func referenceStaysText() {
        let blocks = MarkdownDocument("See [the docs][1].\n\n[1]: https://example.com/x").blocks
        #expect(blocks[0].inline?.text == "See [the docs][1].")
        #expect(blocks[1].inline?.text == "[1]: https://example.com/x")
        #expect(blocks[1].inline?.runs.last?.link?.absoluteString == "https://example.com/x")
    }

    @Test func longListContinuesItsNumbers() {
        let blocks = MarkdownDocument((0..<500).map { _ in "1. item\n" }.joined()).blocks
        #expect(blocks.count == 500)
        guard case .listItem(let item)? = blocks.last?.content else { return #expect(Bool(false)) }
        #expect(item.marker == .number(500))
    }

    @Test func longTableContinuesWithItsHeader() {
        let rows = (0..<1000).map { "| \($0) | x |\n" }.joined()
        let blocks = MarkdownDocument("| n | v |\n|---|---|\n" + rows).blocks
        let tables = blocks.compactMap { block -> MarkdownTable? in
            if case .table(let table) = block.content { table } else { nil }
        }
        #expect(tables.count == blocks.count)
        #expect(tables.allSatisfy { $0.header.map(\.text) == ["n", "v"] })
        #expect(tables.flatMap(\.rows).map { $0[0].text } == (0..<1000).map(String.init))
    }

    /// A cut in a long block of a quote or an item does not change what comes after it.
    @Test(arguments: [
        ("1. Create:\n   ```py\n", "   "), ("- a\n  > ```py\n", "  > "), ("> ~~~ py\n", "> "), ("> - ```py\n", ">   "),
    ])
    func longCodeInAContainerStaysCode(start: String, prefix: String) {
        let code = (0..<4000).map { "x = \($0)  # **a**" }
        let closer = start.contains("~") ? "~~~" : "```"
        let text = start + code.map { prefix + $0 + "\n" }.joined() + prefix + closer + "\n" + prefix + "in **it**\n\nNext **step**\n"
        let blocks = MarkdownDocument(text).blocks
        #expect(blocks.last?.inline?.text == "Next step")
        let shown = pieces(blocks)
        #expect(shown.filter { $0.hasPrefix("code ") }.map { $0.dropFirst(5) }.joined(separator: "\n") == code.joined(separator: "\n"))
        #expect(shown.filter { $0.hasPrefix("text ") } == (start.hasPrefix("1") ? ["text Create:"] : start.hasPrefix("- a") ? ["text a"] : [])
            + ["text in it", "text Next step"])
    }

    @Test(arguments: ["", "> ", "- ", "> 1. "], [2, 1500]) func longTableInAContainerStaysATable(prefix: String, headSize: Int) {
        let next = String(prefix.map { $0 == ">" ? ">" : " " })
        let head = "| n | \(String(repeating: "v", count: headSize)) |"
        let rows = (0..<900).map { "\(next)| \($0) | *x* |\n" }.joined()
        let shown = pieces(MarkdownDocument("\(prefix)\(head)\n\(next)|--:|---|\n\(rows)\nend").blocks)
        #expect(shown.filter { $0.hasPrefix("text") } == ["text end"])
        let numbers = shown.compactMap { $0.hasPrefix("cell ") ? Int($0.dropFirst(5)) : nil }
        #expect(numbers == Array(0..<900))
    }

    @Test func longCodeKeepsItsText() {
        let code = (0..<5000).map { "line \($0)" }.joined(separator: "\n") + "\n" + String(repeating: "א", count: 100_000)
        guard case .code(let block)? = MarkdownDocument("```text\n\(code)\n```\n").blocks.first?.content else {
            return #expect(Bool(false))
        }
        #expect(block.text == code)
        #expect(block.chunks.allSatisfy { $0.utf8.count <= 64 * 1024 })
    }

    /// The model stays usable for text that makes a simple parser slow or ends its stack.
    @Test(arguments: [
        "> ", "- ", "1. ", "*a ", "**a", "[", "![", "[a](", "`", "```\n", "$$", "\\(", "\\[ ", "| a ", "a\n", "|\n", "\n",
        "<", "<!--", "&", "\\", "~~", "_a ", "https://a", "a@b.c ", "- a\n", "  ", "\t", "]:", "*", "` `` ", "||||\n|-|-|-|-|\n",
    ])
    func hostileTextIsFast(unit: String) {
        let text = String(repeating: unit, count: 300_000 / unit.utf8.count)
        let start = Date()
        var stream = MarkdownDocument()
        var rest = Substring(text)
        while !rest.isEmpty {
            stream.append(String(rest.prefix(20_000)))
            rest = rest.dropFirst(20_000)
        }
        stream.finish()
        // About 1 second at most in a debug build. A quadratic parser needs minutes.
        #expect(-start.timeIntervalSinceNow < 20)
    }

    @Test func deepNestingShowsTheSource() {
        let text = (0..<40).map { String(repeating: "  ", count: $0) + "- level\($0)" }.joined(separator: "\n")
        let blocks = MarkdownDocument(text).blocks
        #expect(blocks.map(depth).max()! <= MarkdownParser.mostDepth + 1)
        #expect("\(blocks)".contains("level39"))
    }

    // MARK: Outline

    /// Each character on the screen with its styles.
    private func characters(_ blocks: [MarkdownBlock]) -> [String] {
        func inline(_ text: InlineText) -> [String] {
            text.runs.flatMap { run in run.text.map { "\($0) \(run.style.rawValue)" } }
        }
        return blocks.flatMap { block -> [String] in
            switch block.content {
            case .heading(_, let text), .paragraph(let text): inline(text)
            case .listItem(let item): characters(item.blocks)
            case .quote(let blocks): characters(blocks)
            case .table(let table): (table.header + table.rows.joined()).flatMap(inline)
            case .code(let code): code.text.map(String.init)
            case .rule: []
            }
        }
    }

    private func outline(_ block: MarkdownBlock) -> String {
        switch block.content {
        case .heading(let level, _): "h\(level)"
        case .paragraph: "p"
        case .quote(let blocks): ">(\(blocks.map(outline).joined(separator: " ")))"
        case .code(let code): code.isMath ? "math" : "code:\(code.language)"
        case .table: "table"
        case .rule: "rule"
        case .listItem(let item): "\(outline(item.marker))(\(item.blocks.map(outline).joined(separator: " ")))"
        }
    }

    private func outline(_ marker: MarkdownListItem.Marker) -> String {
        switch marker {
        case .bullet: "-"
        case .continued: "+"
        case .number(let number): "\(number)."
        case .task(let isDone): isDone ? "[x]" : "[ ]"
        }
    }

    private func depth(_ block: MarkdownBlock) -> Int {
        switch block.content {
        case .quote(let blocks): 1 + (blocks.map(depth).max() ?? 0)
        case .listItem(let item): 1 + (item.blocks.map(depth).max() ?? 0)
        default: 1
        }
    }
}

extension MarkdownBlock {
    var inline: InlineText? {
        switch content {
        case .paragraph(let text), .heading(_, let text): text
        default: nil
        }
    }
}

struct SeededRandom: RandomNumberGenerator {
    var state: UInt64

    mutating func next() -> UInt64 {
        state = state &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
        return state ^ (state >> 29)
    }
}
