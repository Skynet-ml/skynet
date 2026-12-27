import Foundation
import Testing
@testable import SkynetUI

@Suite struct CodeHighlighterTests {
    private func tokens(_ code: String, _ language: String) -> [CodeToken] {
        var highlighter = CodeHighlighter(language: language)
        return highlighter.tokens(in: code)
    }

    private func texts(_ kind: CodeToken.Kind, _ code: String, _ language: String) -> [String] {
        tokens(code, language).filter { $0.kind == kind }.map(\.text)
    }

    @Test func colorsPython() {
        let code = "def run(x): # שלום\n    return f\"a\\\"b\" + 'é' + 1.5 + Foo\n"
        #expect(texts(.keyword, code, "py") == ["def", "return"])
        #expect(texts(.function, code, "py") == ["run"])
        #expect(texts(.comment, code, "py") == ["# שלום"])
        #expect(texts(.string, code, "py") == ["\"a\\\"b\"", "'é'"])
        #expect(texts(.number, code, "py") == ["1.5"])
        #expect(texts(.type, code, "py") == ["Foo"])
    }

    @Test func colorsTheOtherFamilies() {
        #expect(texts(.property, "{\"a\": \"b\", \"c\": null}", "json") == ["\"a\"", "\"c\""])
        #expect(texts(.property, "a-b: don't # x\n", "yaml") == ["a-b"])
        #expect(texts(.string, "a-b: don't # x\n", "yaml").isEmpty)
        #expect(texts(.keyword, "SELECT a FROM b -- c", "SQL") == ["SELECT", "FROM"])
        #expect(texts(.keyword, "<a href=\"x\">don't</a><!-- c -->", "html") == ["<a", ">", "</a>"])
        #expect(texts(.string, "<a href=\"x\">don't</a>", "html") == ["\"x\""])
        #expect(texts(.inserted, "@@ -1 +1 @@\n-a\n+b\n c", "diff") == ["+b\n"])
        #expect(texts(.comment, "echo a#b # c", "sh") == ["# c"])
        #expect(texts(.keyword, "fn f<'a>(x: &'a str)", "rust") == ["fn"])
    }

    @Test func openStringAndCommentContinueInTheNextChunk() {
        var highlighter = CodeHighlighter(language: "ts")
        #expect(highlighter.tokens(in: "/* a\n").map(\.kind) == [.comment])
        #expect(highlighter.tokens(in: "b */ `c\n").map(\.kind) == [.comment, .plain, .string])
        #expect(highlighter.tokens(in: "d` if").map(\.kind) == [.string, .plain, .keyword])
    }

    @Test func unknownLanguageHasNoColors() {
        #expect(tokens("graph TD", "mermaid") == [CodeToken(kind: .plain, text: "graph TD")])
        #expect(tokens("", "mermaid").isEmpty)
    }

    static let languages = [
        "py", "ts", "swift", "json", "yaml", "toml", "sh", "sql", "go", "rs", "c", "java", "css", "html", "diff", "x",
    ]

    @Test(arguments: languages) func tokensKeepTheText(language: String) {
        let parts = ["\"", "'", "`", "\"\"\"", "/*", "*/", "//", "#", "<!--", "-->", "<", ">", "\\", "\n", "a", "שלום", "🎉", "1.", ":", "+"]
        var random = SeededRandom(state: 7)
        for _ in 0..<500 {
            let code = (0..<20).map { _ in parts.randomElement(using: &random)! }.joined()
            #expect(tokens(code, language).map(\.text).joined() == code)
        }
    }

    @Test(arguments: languages) func largeInputIsFast(language: String) {
        let start = Date()
        for unit in ["\"", "/*", "a ", "\\", "<", "'''", "a:", "    ", "`x"] {
            _ = tokens(String(repeating: unit, count: 100_000), language)
        }
        // Below 2 seconds in a debug build.
        #expect(-start.timeIntervalSinceNow < 20)
    }

    @Test func cacheGivesTheTokensOfAGrowingCode() {
        let cache = CodeTokenCache()
        #expect(cache.tokens(for: ["/* a\n", "b */ if"], language: "ts").last?.map(\.kind) == [.comment, .plain, .keyword])
        #expect(cache.tokens(for: ["/* a\n", "b */ if x\n", "y"], language: "ts").map { $0.map(\.text).joined() }
            == ["/* a", "b */ if x", "y"])
        // Another first chunk changes the colors of the next one.
        #expect(cache.tokens(for: ["a\n", "b */ if"], language: "ts").last?.first?.kind == .plain)
        #expect(cache.tokens(for: ["a\n"], language: "sh").count == 1)
    }

    @Test func hebrewCommentInCodeStartsAtTheLeft() {
        let tokens = CodeTokenCache().tokens(for: ["x = 1\n# שלום\n"], language: "py")[0]
        #expect(tokens.map(\.text).joined() == "\u{200E}x = 1\n\u{200E}# שלום")
        #expect(tokens.last?.kind == .comment)
    }
}
