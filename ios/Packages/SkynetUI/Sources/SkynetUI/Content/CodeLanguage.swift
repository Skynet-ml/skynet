/// What the highlighter knows about one language.
struct CodeLanguage: Sendable {
    struct Quote {
        let mark: [UInt8]
        /// The string can go over more than one line.
        var isMultiline = false
        /// A `\` keeps the next character in the string.
        var hasEscapes = true
        /// In a word it is an apostrophe, as in `don't`.
        var isApostrophe = false
    }

    var keywords: Set<String> = []
    var lineComments: [[UInt8]] = []
    /// `#` in a word starts no comment.
    var hashNeedsSpace = false
    var blockComment: (start: [UInt8], end: [UInt8])?
    var nestsComments = false
    /// The longest first.
    var quotes: [Quote] = []
    var ignoresCase = false
    /// A name before this character is a key.
    var keyMark: UInt8?
    /// Text without quotes is common.
    var hasBareText = false
    var hasRegex = false
    /// `'` is around one character, or it starts a lifetime.
    var hasLifetimes = false
    var isMarkup = false
    var isDiff = false

    static func isWord(_ byte: UInt8) -> Bool {
        switch byte {
        case UInt8(ascii: "a")...UInt8(ascii: "z"), UInt8(ascii: "A")...UInt8(ascii: "Z"),
             UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "_"), 0x80...: true
        default: false
        }
    }

    static func named(_ name: String) -> CodeLanguage? { byName[name.lowercased()] }

    private static let byName: [String: CodeLanguage] = {
        var result: [String: CodeLanguage] = [:]
        for (names, language) in all { for name in words(names) { result[name] = language } }
        return result
    }()

    private static func words(_ text: String) -> [String] { text.split(whereSeparator: \.isWhitespace).map(String.init) }

    private static func quote(
        _ mark: String, multiline: Bool = false, escapes: Bool = true, apostrophe: Bool = false
    ) -> Quote {
        Quote(mark: Array(mark.utf8), isMultiline: multiline, hasEscapes: escapes, isApostrophe: apostrophe)
    }

    private static let simpleQuotes = [quote("\""), quote("'")]
    private static let hash = [Array("#".utf8)]
    private static let slashes = [Array("//".utf8)]
    private static let colon = UInt8(ascii: ":")

    private static func cLike(_ keywords: String, quotes: [Quote] = simpleQuotes) -> CodeLanguage {
        CodeLanguage(
            keywords: Set(words(keywords)), lineComments: slashes,
            blockComment: (Array("/*".utf8), Array("*/".utf8)), quotes: quotes
        )
    }

    private static func with(_ language: CodeLanguage, _ change: (inout CodeLanguage) -> Void) -> CodeLanguage {
        var copy = language
        change(&copy)
        return copy
    }

    private static let cFamily = """
        abstract auto bool boolean break byte case catch char class const constexpr continue data default delete do \
        double else enum explicit extends extern false final finally float for foreach fun goto if implements import in \
        inline instanceof int interface internal is long namespace new null nullptr object operator override package \
        private protected public return short signed sizeof static string struct super switch synchronized template this \
        throw throws true try typedef typename union unsigned using val var virtual void volatile when while
        """

    private static let all: [(String, CodeLanguage)] = [
        ("python py", CodeLanguage(
            keywords: Set(words("""
                False None True and as assert async await break case class continue def del elif else except finally for \
                from global if import in is lambda match nonlocal not or pass raise return try while with yield self
                """)),
            lineComments: hash,
            quotes: [quote("\"\"\"", multiline: true), quote("'''", multiline: true)] + simpleQuotes
        )),
        ("javascript js jsx mjs cjs typescript ts tsx", with(cLike("""
            abstract any as async await boolean break case catch class const continue debugger declare default delete do \
            else enum export extends false finally for from function get if implements import in instanceof interface keyof \
            let namespace never new null number of private protected public readonly return set static string super switch \
            this throw true try type typeof undefined unknown var void while yield
            """, quotes: simpleQuotes + [quote("`", multiline: true)])) { $0.hasRegex = true }),
        ("swift", with(cLike("""
            Any Self actor any as associatedtype async await break case catch class continue default defer deinit do else \
            enum extension fallthrough false fileprivate final for func guard if import in init inout internal is lazy let \
            mutating nil open operator override private protocol public repeat return self some static struct subscript \
            super switch throw throws true try typealias var weak where while
            """, quotes: [quote("\"\"\"", multiline: true), quote("\"")])) { $0.nestsComments = true }),
        ("json jsonc json5", CodeLanguage(
            keywords: ["true", "false", "null"], lineComments: slashes, quotes: simpleQuotes, keyMark: colon
        )),
        ("yaml yml", CodeLanguage(
            keywords: ["true", "false", "null", "yes", "no", "on", "off"], lineComments: hash, hashNeedsSpace: true,
            quotes: [quote("\"", apostrophe: true), quote("'", escapes: false, apostrophe: true)],
            keyMark: colon, hasBareText: true
        )),
        ("toml", CodeLanguage(
            keywords: ["true", "false"], lineComments: hash,
            quotes: [
                quote("\"\"\"", multiline: true), quote("'''", multiline: true, escapes: false),
                quote("\""), quote("'", escapes: false),
            ],
            keyMark: UInt8(ascii: "=")
        )),
        ("ini", CodeLanguage(
            lineComments: hash + [Array(";".utf8)], hashNeedsSpace: true,
            quotes: [quote("\""), quote("'", apostrophe: true)], keyMark: UInt8(ascii: "="), hasBareText: true
        )),
        ("bash sh shell zsh dockerfile makefile", CodeLanguage(
            keywords: Set(words("""
                if then else elif fi for in do done while until case esac function return export local set unset source exit \
                FROM RUN COPY ADD CMD ENTRYPOINT ENV ARG WORKDIR EXPOSE USER VOLUME LABEL
                """)),
            lineComments: hash, hashNeedsSpace: true,
            quotes: [quote("\"", multiline: true), quote("'", multiline: true, escapes: false, apostrophe: true)],
            hasBareText: true
        )),
        ("sql", CodeLanguage(
            keywords: Set(words("""
                select from where and or not null is in as on join left right inner outer full cross group by order having \
                limit offset insert into values update set delete create table index view drop alter add column primary key \
                foreign references unique default constraint case when then else end distinct union all exists between like \
                with returning true false asc desc begin commit rollback
                """)),
            lineComments: [Array("--".utf8)], blockComment: (Array("/*".utf8), Array("*/".utf8)),
            quotes: [quote("'", multiline: true, escapes: false), quote("\"", escapes: false)], ignoresCase: true
        )),
        ("go", cLike("""
            break case chan const continue default defer else fallthrough false for func go goto if import interface iota \
            map nil package range return select struct switch true type var
            """, quotes: simpleQuotes + [quote("`", multiline: true, escapes: false)])),
        ("rust rs", with(cLike("""
            Self as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod \
            move mut pub ref return self static struct super trait true type unsafe use where while
            """, quotes: [quote("\"", multiline: true)])) {
            $0.nestsComments = true
            $0.hasLifetimes = true
        }),
        ("c h cpp c++ cc hpp objectivec objc", cLike(cFamily)),
        ("java", cLike(cFamily, quotes: [quote("\"\"\"", multiline: true)] + simpleQuotes)),
        ("csharp cs c#", cLike(cFamily, quotes: [quote("\"\"\"", multiline: true, escapes: false)] + simpleQuotes)),
        ("kotlin kt", with(cLike(cFamily, quotes: [quote("\"\"\"", multiline: true, escapes: false)] + simpleQuotes)) {
            $0.nestsComments = true
        }),
        ("css", with(cLike("")) {
            $0.lineComments = []
            $0.keyMark = colon
        }),
        ("scss less", with(cLike("")) { $0.keyMark = colon }),
        ("html xml svg vue", CodeLanguage(
            blockComment: (Array("<!--".utf8), Array("-->".utf8)),
            // Only in a tag.
            quotes: [quote("\"", multiline: true, escapes: false), quote("'", multiline: true, escapes: false)],
            isMarkup: true
        )),
        ("diff patch", CodeLanguage(isDiff: true)),
    ]
}
