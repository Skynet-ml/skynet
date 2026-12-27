import Foundation
import Testing

@testable import Skynet

@Suite struct ComputerGitTextTests {
    @Test func codeStaysLeftToRightAndShowsHiddenCharacters() {
        #expect(ComputerGitText.code("תיקון/login") == "\u{2066}תיקון/login\u{2069}")
        for hidden in [
            "\u{202E}", "\u{2066}", "\u{200B}", "\u{200D}", "\u{00AD}", "\u{00A0}", "\u{3164}", "\u{FE0F}", "\u{2800}",
            "\n", "\u{E0041}",
        ] {
            #expect(ComputerGitText.code("ma" + hidden + "in") == "\u{2066}ma\u{FFFD}in\u{2069}")
        }
    }

    @Test func aNameKeepsTheJoinersThatPersianAndEmojiNeed() {
        #expect(ComputerGitText.name("می\u{200C}شود 👩\u{200D}💻") == "\u{2068}می\u{200C}شود 👩\u{200D}💻\u{2069}")
        #expect(ComputerGitText.name("a\u{202E}b") == "\u{2068}a\u{FFFD}b\u{2069}")
    }

    @Test func aMessageFollowsItsFirstLetter() {
        #expect(ComputerGitText.isRightToLeft("1. תיקון של login") == true)
        #expect(ComputerGitText.isRightToLeft("إصلاح") == true)
        #expect(ComputerGitText.isRightToLeft("- Fix תיקון") == false)
        #expect(ComputerGitText.isRightToLeft("修正") == false)
        #expect(ComputerGitText.isRightToLeft("123 !") == nil)
    }

    @Test func refusesTheBranchNamesThatGitRefuses() {
        for name in ["main", "fix/login-2", "תיקון", "a.b", "v1@2"] { #expect(ComputerGitBranchName.isValid(name)) }
        for name in [
            "", "-f", "--force", "@", "HEAD", "a..b", "a b", "/a", "a/", "a//b", ".a", "a/.b", "a.lock", "a.lock/b",
            "a.", "a~1", "a^", "a:b", "a?", "a*", "a[", "a\\b", "a@{1}", "a\u{202E}b", "a\u{200B}", "a\nb",
        ] {
            #expect(!ComputerGitBranchName.isValid(name), "\(name)")
        }
    }

    @Test func suggestsAFreeBranchName() {
        func name(_ title: String, _ existing: [String] = []) -> String {
            ComputerGitBranchName.suggestion(for: title, existing: existing)
        }
        #expect(name("Fix: the Login bug!") == "skynet/fix-the-login-bug")
        #expect(name("תיקון") == "skynet/changes" && name("") == "skynet/changes")
        #expect(name("Fix", ["Skynet/Fix", "skynet/fix-2"]) == "skynet/fix-3")
        #expect(name(String(repeating: "word ", count: 50)) == "skynet/word-word-word-word-word-word")
        #expect(name(String(repeating: "x", count: 90)) == "skynet/changes")
        for title in ["a..b", "-x", "a.lock"] { #expect(ComputerGitBranchName.isValid(name(title))) }
    }

    @Test func eachProblemHasItsOwnText() {
        let keys = ComputerGitProblem.allCases.map(\.textKey)
        #expect(Set(keys).count == keys.count)
    }
}
