import Foundation
import Testing

@testable import Skynet

@Suite struct ComputerGitTextTests {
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
            "a\u{00A0}b", "a\u{3164}", "a\u{FE0F}", "a\u{2800}b", "a\tb",
        ] {
            #expect(!ComputerGitBranchName.isValid(name), "\(name)")
        }
    }

    @Test func aDiffOfAWindowsFileHasNoMarkAtEachLine() {
        #expect(ComputerGitDiff.lines(of: "@@\r\n-\ta\r\n+b\u{2028}c\n") == ["@@", "-    a", "+b\u{2028}c", ""])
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

    @Test func aStepWithAnUnknownResultDoesNotSayThatItFailed() {
        for problem in ComputerGitProblem.allCases {
            let isUnknown = problem == .answerLost || problem == .pullRequestNotConfirmed
            let key = ComputerGit.Step.State.failed(problem).textKey
            #expect(key == "mobile.computer_git.step." + (isUnknown ? "not_known" : "failed"), "\(problem)")
        }
    }
}
