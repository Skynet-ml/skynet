import Foundation
import Testing

@testable import SkynetCore

struct ChatComposerTextTests {
    @Test(arguments: ["", "a", "a\nb\n\nc\n", String(repeating: "line of text\n", count: 1000)])
    func thePartsOfATextAreAllOfIt(text: String) {
        let parts = chatTextParts(text, longest: 100)
        #expect(parts.joined(separator: "\n") == text)
        #expect(parts.allSatisfy { $0.utf8.count <= 100 })
    }

    @Test func aVeryLongLineStaysWhole() {
        let line = String(repeating: "x", count: 500)
        #expect(chatTextParts("a\n\(line)\nb", longest: 100) == ["a", line, "b"])
    }

    @Test func aMessageShowsNoBlockOfAFile() {
        let block = "<attached_file name=\"a.md\" id=\"1\">\npath: attachments/m/a.md\n</attached_file>"
        #expect(ChatMessage(role: .user, text: "Read it\n\n\(block)\n\n\(block)").shownText == "Read it")
        #expect(ChatMessage(role: .user, text: block).shownText == "")
        #expect(ChatMessage(role: .user, text: " a <b> ").shownText == " a <b> ")
        #expect(ChatMessage(role: .assistant, text: block).shownText == block)
    }

    @Test func theLimitsAreInTheTexts() {
        #expect(ChatComposer.Notice.tooManyFiles(limit: 20).phrase.argument == "20")
        var file = ChatDraftFile(id: UUID(), name: "a", kind: .image)
        file.status = .failed(.tooLarge(limit: ChatFileLimit.imageBytes))
        #expect(file.phrase == ChatPhrase("mobile.composer.file.too_large", 3))
        #expect(ChatComposer.Notice.emptyBalance.phrase.key == "mobile.money.balance_too_low")
    }
}

struct ChatPhotoRuleTests {
    @Test func aLargePhotoGetsSmallerStepByStep() {
        let steps = ChatPhotoRule.steps(longestSide: 4032)
        #expect(steps.first == .init(longestSide: 3072, quality: 0.85))
        #expect(steps.last == .init(longestSide: 1024, quality: 0.5))
        for (step, next) in zip(steps, steps.dropFirst()) {
            #expect(next.longestSide < step.longestSide || next.quality < step.quality)
        }
    }

    @Test func aSmallPhotoKeepsItsSize() {
        let steps = ChatPhotoRule.steps(longestSide: 800)
        #expect(steps.map(\.longestSide) == [800, 800, 800, 800])
        #expect(steps.map(\.quality) == [0.85, 0.7, 0.6, 0.5])
    }

    @Test func theFirstTryThatTheServerTakesWins() {
        var tries: [ChatPhotoRule.Step] = []
        func write(_ size: @escaping (ChatPhotoRule.Step) -> Int) -> Data? {
            tries = []
            return ChatPhotoRule.firstThatFits(longestSide: 4032) { step in
                tries.append(step)
                return Data(count: size(step))
            }
        }
        #expect(write { _ in ChatFileLimit.imageBytes }?.count == ChatFileLimit.imageBytes)
        #expect(tries.count == 1)
        #expect(write { $0.longestSide > 2048 ? 9_000_000 : 1000 }?.count == 1000)
        #expect(tries.last == .init(longestSide: 2048, quality: 0.8))
        #expect(write { _ in ChatFileLimit.imageBytes + 1 } == nil)
        #expect(tries.count == 6)
        #expect(ChatPhotoRule.firstThatFits(longestSide: 100) { _ in nil } == nil)
    }

    @Test func onlyAGIFKeepsItsBytes() {
        #expect(!ChatPhotoRule.mustRewrite(Data("GIF89a".utf8)))
        #expect(ChatPhotoRule.mustRewrite(Data([0xFF, 0xD8, 0xFF])))
    }

    /// The expected names are the answers of `_safe_filename` in `chat_media.py`, but for the ones with a comment.
    private static let names: [(String, String)] = [
        ("notes.md", "notes.md"), ("a\"b.md", "ab.md"), ("dir/notes.md", "notes.md"), ("C:\\dir\\notes.md", "notes.md"),
        ("a\r\nb\u{0}\u{1F}\u{7F}.md", "ab.md"), ("  notes.md \t", "notes.md"), ("e\u{301}.md", "\u{E9}.md"),
        ("\"\"", "file"), ("", "file"), ("dir/", "file"), (" ", "file"), (".env", ".env"),
        ("v1. my notes", "v1. my notes"),
        (String(repeating: "a", count: 199) + " b", String(repeating: "a", count: 199)),
        // These name no file.
        (".", "file"), ("..", "file"),
        // The ending stays.
        (String(repeating: "a", count: 300) + ".md", String(repeating: "a", count: 197) + ".md"),
    ]

    @Test(arguments: names) func aNameIsCleanAsOnTheServer(_ name: String, _ expected: String) {
        let clean = ChatFileName.make(name, .document, beside: [])
        #expect(Array(clean.unicodeScalars) == Array(expected.unicodeScalars))
        #expect(ChatFileName.make(clean, .document, beside: []) == clean)
    }

    @Test func aPhotoNeverGetsTheNameOfAnotherOne() {
        var names = ChatPhotoNames()
        #expect(names.next(beside: []) == "photo-1")
        #expect(names.next(beside: ["photo-1"]) == "photo-2")
        // The person removed the first one, or the newest one.
        #expect(names.next(beside: ["photo-2"]) == "photo-3")
        #expect(names.next(beside: []) == "photo-4")
        // A file from the Files app can have such a name too.
        #expect(names.next(beside: ["Photo-5.JPG", "photo-6.png"]) == "photo-7")
    }
}
