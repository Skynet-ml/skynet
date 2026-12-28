import Testing

@testable import SkynetUI

@Suite struct CodeTextTests {
    private static let texts = [
        "one line": String(repeating: "let a=1;", count: 125_000),
        "Hebrew": String(repeating: "שלום", count: 50_000),
        // Characters of several code points: an accent, a family and a flag. None is ASCII at its end.
        "accents": String(repeating: "e\u{301}", count: 60_000),
        "families": String(repeating: "\u{1F468}\u{200D}\u{1F469}\u{200D}\u{1F467}", count: 9_000),
        "flags": "x" + String(repeating: "\u{1F1EE}\u{1F1F1}", count: 30_000),
        "CRLF": String(repeating: "a line\r\n", count: 40_000) + "end",
        "CRLF at each cut": String(repeating: String(repeating: "x", count: 16_383) + "\r\n", count: 8) + "end",
        "short lines": String(repeating: "a\n", count: 100_000) + "end",
    ]

    @Test(arguments: texts.keys.sorted())
    func noChunkIsLargerThanAViewCanDraw(name: String) throws {
        let text = try #require(Self.texts[name])
        let code = CodeText(language: "js", text: text)
        #expect(code.chunks.allSatisfy { $0.utf8.count <= CodeText.longestChunkBytes + CodeText.lineBytes })
        #expect(code.text.utf8.elementsEqual(text.utf8))
        // Each character is whole in one chunk.
        #expect(code.chunks.reduce(0) { $0 + $1.count } == text.count)
    }

    /// One character can be larger than a chunk. Then the cut goes between two of its code points.
    @Test func aCharacterOf100KBIsCutToo() {
        let text = "e" + String(repeating: "\u{301}", count: 50_000)
        let code = CodeText(language: "", text: text)
        #expect(code.chunks.allSatisfy { $0.utf8.count <= CodeText.longestChunkBytes + CodeText.lineBytes })
        #expect(code.text.utf8.elementsEqual(text.utf8))
    }

    @Test func theLastLineEndIsNoLine() {
        #expect(CodeText(language: "", text: "a\n").text == "a")
        #expect(CodeText(language: "", text: "a\r\n").text == "a")
        #expect(CodeText(language: "", text: "a\n\n").text == "a\n")
        #expect(CodeText(language: "", text: "").chunks.isEmpty)
    }

    /// "Show more" opens about 64 KB, also when the chunks are large.
    @Test(arguments: texts.keys.sorted())
    func onePartIsNeverMuchText(name: String) throws {
        let code = CodeText(language: "js", text: try #require(Self.texts[name]))
        var before = 0
        for parts in 1...200 {
            let count = code.chunkCount(parts: parts)
            #expect(count > before)
            let bytes = code.chunks[before..<count].reduce(0) { $0 + $1.utf8.count }
            #expect(bytes <= 64 * 1024 + CodeText.longestChunkBytes + CodeText.lineBytes)
            before = count
            if count == code.chunks.count { return }
        }
        Issue.record("the last chunk never shows")
    }

    // MARK: On the screen

    /// A view wider than the screen of the system can draw stays empty.
    @Test(arguments: ["one line", "Hebrew", "flags", "CRLF"])
    func aLongLineGoesOnInTheNextLine(name: String) throws {
        let text = try #require(Self.texts[name])
        let code = CodeText(language: "js", text: text)
        let shown = CodeTokenCache().tokens(for: code.chunks, language: "js").map { $0.map(\.text).joined() }
        let marks: Set<Unicode.Scalar> = ["\n", "\r", "\u{200E}"]
        for chunk in shown {
            for line in chunk.unicodeScalars.split(separator: "\n") {
                #expect(String(line).count <= CodeTokenCache.longestLine + 1)
            }
        }
        // Nothing is left out.
        #expect(
            shown.joined().unicodeScalars.filter { !marks.contains($0) }
                .elementsEqual(text.unicodeScalars.filter { !marks.contains($0) }))
        #expect(!shown.contains { $0.unicodeScalars.contains("\r") })
    }

    @Test func aNormalLineStaysOneLine() {
        let line = String(repeating: "x", count: CodeTokenCache.longestLine)
        let shown = CodeTokenCache().tokens(for: ["\(line)\n\(line)y\n"], language: "")[0]
        #expect(shown.map(\.text).joined() == "\(line)\n\(line)\ny")
        #expect(CodeTokenCache().tokens(for: ["a\r\nb\r\n"], language: "")[0].map(\.text).joined() == "a\nb")
    }

    /// A comment and an open string stop before the line feed, so the CR and the LF are in two tokens.
    @Test(arguments: ["a // c\r\n", "a \"open\r\n", "// c\r\nb\r\n"])
    func aSplitLineEndLeavesNoReturn(text: String) {
        let shown = CodeTokenCache().tokens(for: [text], language: "js")[0].map(\.text).joined()
        #expect(shown == text.replacing("\r\n", with: "\n").dropLast())
    }
}
