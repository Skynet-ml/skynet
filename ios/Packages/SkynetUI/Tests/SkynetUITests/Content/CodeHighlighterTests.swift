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

    @Test(arguments: [
        ("py", "x = 1#note\nf()# \"a", ["#note", "# \"a"]), ("toml", "a = 1#note", ["#note"]), ("yaml", "a: b#c #d", ["#d"]),
        ("sh", "echo a#b $# ${#x} #c\nls;#d", ["#c", "#d"]), ("dockerfile", "RUN a#b #c", ["#c"]),
        ("ini", "; a\nb = c # d", ["; a", "# d"]), ("scss", "a { b: url(https://x.y) } // c's", ["// c's"]),
        ("swift", "/* a /* b */ c */ d", ["/* a /* b */ c */"]), ("rust", "/* a /* b */ c */ d", ["/* a /* b */ c */"]),
        ("c", "/* a /* b */ c", ["/* a /* b */"]), ("ts", #"x.replace(/\/*$/, 1) // a"#, ["// a"]),
        ("js", #"/https?:\/\//.test(x) // b"#, ["// b"]), ("js", "a / b // c", ["// c"]),
    ] as [(String, String, [String])])
    func findsTheComments(language: String, code: String, comments: [String]) {
        #expect(texts(.comment, code, language) == comments)
    }

    @Test(arguments: [
        ("sh", "curl -d '{\n \"a\": 1\n}' x", ["'{\n \"a\": 1\n}'"]), ("sh", #"a 'b\' c \"d"#, [#"'b\'"#]),
        ("sh", "echo foo\"${b}\"\nls", ["\"${b}\""]), ("go", #"a := `\` + b"#, [#"`\`"#]), ("sql", #"x = 'C:\' and y"#, [#"'C:\'"#]),
        ("yaml", "a: '''b'\nc: d", ["'''b'"]), ("toml", #"a = 'C:\' # b"#, [#"'C:\'"#]),
        ("java", "a = \"\"\"\n it's\n\"\"\"; b", ["\"\"\"\n it's\n\"\"\""]), ("kotlin", #"a = """\"""; b"#, [#""""\""""#]),
        ("rust", #"a == '"' && b::<'a>('\'', 'c')"#, [#"'"'"#, #"'\''"#, "'c'"]), ("cpp", "int a = 1'000'000; b", []),
        ("js", #"a.split(/['"]/g, 1)"#, [#"/['"]/g"#]), ("js", "a = b / c / d", []),
        ("svg", "<path d=\"M0\n 1\" x='y'/>", ["\"M0\n 1\"", "'y'"]), ("html", "a < b's <i>", []), ("py", #"r"\d" + 1"#, [#""\d""#]),
    ] as [(String, String, [String])])
    func findsTheStrings(language: String, code: String, strings: [String]) {
        #expect(texts(.string, code, language) == strings)
    }

    @Test func keyAndNumberEndWhereTheLanguageSays() {
        #expect(texts(.property, "url: https://a.b:80\nrun: A=1", "yaml") == ["url", "run"])
        #expect(texts(.property, "a = \"b\"\nd=1", "toml") == ["a", "d"])
        #expect(texts(.number, "0..<10 1.5 2.max(3)", "swift") == ["0", "10", "1.5", "2", "3"])
        #expect(texts(.number, "1'000'000", "cpp") == ["1'000'000"])
    }
}
