/// What the highlighter knows about one language.
struct CodeLanguage: Sendable {
    var keywords: Set<String> = []
    var lineComments: [[UInt8]] = []
    var blockComment: (start: [UInt8], end: [UInt8])?
    /// The longest first. A quote with 3 characters and a backtick go over more than one line.
    var quotes: [[UInt8]] = []
    var ignoresCase = false
    /// A name before `:` or `=` is a key.
    var hasKeys = false
    /// Text without quotes is common, so `don't` starts no string.
    var hasBareText = false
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

    private static func quotes(_ text: String) -> [[UInt8]] { words(text).map { Array($0.utf8) } }

    private static func cLike(_ keywords: String, quotes marks: String = "\" '") -> CodeLanguage {
        CodeLanguage(
            keywords: Set(words(keywords)), lineComments: [Array("//".utf8)],
            blockComment: (Array("/*".utf8), Array("*/".utf8)), quotes: quotes(marks)
        )
    }

    private static let all: [(String, CodeLanguage)] = [
        ("python py", CodeLanguage(
            keywords: Set(words("""
                False None True and as assert async await break case class continue def del elif else except finally for \
                from global if import in is lambda match nonlocal not or pass raise return try while with yield self
                """)),
            lineComments: [Array("#".utf8)], quotes: quotes("\"\"\" ''' \" '")
        )),
        ("javascript js jsx mjs cjs typescript ts tsx", cLike("""
            abstract any as async await boolean break case catch class const continue debugger declare default delete do \
            else enum export extends false finally for from function get if implements import in instanceof interface keyof \
            let namespace never new null number of private protected public readonly return set static string super switch \
            this throw true try type typeof undefined unknown var void while yield
            """, quotes: "\" ' `")),
        ("swift", cLike("""
            Any Self actor any as associatedtype async await break case catch class continue default defer deinit do else \
            enum extension fallthrough false fileprivate final for func guard if import in init inout internal is lazy let \
            mutating nil open operator override private protocol public repeat return self some static struct subscript \
            super switch throw throws true try typealias var weak where while
            """, quotes: "\"\"\" \"")),
        ("json jsonc json5", CodeLanguage(
            keywords: ["true", "false", "null"], lineComments: [Array("//".utf8)], quotes: quotes("\" '"), hasKeys: true
        )),
        ("yaml yml toml ini", CodeLanguage(
            keywords: ["true", "false", "null", "yes", "no", "on", "off"], lineComments: [Array("#".utf8)],
            quotes: quotes("\"\"\" ''' \" '"), hasKeys: true, hasBareText: true
        )),
        ("bash sh shell zsh dockerfile makefile", CodeLanguage(
            keywords: Set(words("""
                if then else elif fi for in do done while until case esac function return export local set unset source exit \
                FROM RUN COPY ADD CMD ENTRYPOINT ENV ARG WORKDIR EXPOSE USER VOLUME LABEL
                """)),
            lineComments: [Array("#".utf8)], quotes: quotes("\" '"), hasBareText: true
        )),
        ("sql", CodeLanguage(
            keywords: Set(words("""
                select from where and or not null is in as on join left right inner outer full cross group by order having \
                limit offset insert into values update set delete create table index view drop alter add column primary key \
                foreign references unique default constraint case when then else end distinct union all exists between like \
                with returning true false asc desc begin commit rollback
                """)),
            lineComments: [Array("--".utf8)], blockComment: (Array("/*".utf8), Array("*/".utf8)),
            quotes: quotes("' \""), ignoresCase: true
        )),
        ("go", cLike("""
            break case chan const continue default defer else fallthrough false for func go goto if import interface iota \
            map nil package range return select struct switch true type var
            """, quotes: "\" ' `")),
        // `'` also starts a lifetime, so it is no quote.
        ("rust rs", cLike("""
            Self as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod \
            move mut pub ref return self static struct super trait true type unsafe use where while
            """, quotes: "\"")),
        ("c h cpp c++ cc hpp csharp cs c# java kotlin kt objectivec objc", cLike("""
            abstract auto bool boolean break byte case catch char class const constexpr continue data default delete do \
            double else enum explicit extends extern false final finally float for foreach fun goto if implements import in \
            inline instanceof int interface internal is long namespace new null nullptr object operator override package \
            private protected public return short signed sizeof static string struct super switch synchronized template this \
            throw throws true try typedef typename union unsigned using val var virtual void volatile when while
            """)),
        ("css scss less", CodeLanguage(
            lineComments: [], blockComment: (Array("/*".utf8), Array("*/".utf8)), quotes: quotes("\" '"), hasKeys: true
        )),
        ("html xml svg vue", CodeLanguage(blockComment: (Array("<!--".utf8), Array("-->".utf8)), isMarkup: true)),
        ("diff patch", CodeLanguage(isDiff: true)),
    ]
}
