import Testing
@testable import SkynetUI

@Suite struct UnifiedDiffTests {
    private let diff = #"""
        diff --git a/src/main.py b/src/main.py
        index 1..2 100644
        --- a/src/main.py
        +++ b/src/main.py
        @@ -1,3 +1,3 @@ def main():
         import os
        --- old
        +++ new

        @@ -10 +10,2 @@
        -last
        \ No newline at end of file
        +last
        +more
        diff --git a/old name.md b/new name.md
        similarity index 100%
        rename from old name.md
        rename to new name.md
        diff --git a/logo.png b/logo.png
        new file mode 100644
        index 0..1
        Binary files /dev/null and b/logo.png differ
        diff --git "a/\327\251.txt" "b/\327\251.txt"
        deleted file mode 100644
        --- "a/\327\251.txt"
        +++ /dev/null
        @@ -1 +0,0 @@
        -x
        """#

    @Test func readsFilesAndTheirState() {
        let files = UnifiedDiff(diff).files
        #expect(files.map(\.path) == ["src/main.py", "new name.md", "logo.png", "ש.txt"])
        #expect(files.map(\.status) == [.modified, .renamed, .added, .deleted])
        #expect(files.map(\.oldPath) == [nil, "old name.md", nil, nil])
        #expect(files.map(\.isBinary) == [false, false, true, false])
        #expect(files.map(\.addedCount) == [3, 0, 0, 0])
        #expect(files.map(\.deletedCount) == [2, 0, 0, 1])
    }

    @Test func numbersTheLines() {
        let rows = UnifiedDiff(diff).files[0].rows
        let lines = rows.compactMap { row -> DiffLine? in if case .line(let line) = row { line } else { nil } }
        #expect(lines.map(\.text) == ["import os", "-- old", "++ new", "", "last", "last", "more"])
        #expect(lines.map(\.oldNumber) == [1, 2, nil, 3, 10, nil, nil])
        #expect(lines.map(\.newNumber) == [1, nil, 2, 3, nil, 10, 11])
        #expect(lines.map(\.isWithoutLineEnd) == [false, false, false, false, true, false, false])
        #expect(rows[0] == .hunk(DiffHunk(oldStart: 1, oldCount: 3, newStart: 1, newCount: 3, section: "def main():")))
    }

    @Test func readsAPlainDiffAndABarePatch() {
        let plain = UnifiedDiff("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\r\n--- /dev/null\n+++ b/y\n@@ -0,0 +1 @@\n+c\n").files
        #expect(plain.map(\.path) == ["x", "y"])
        #expect(plain.map(\.status) == [.modified, .added])
        #expect(plain[0].rows.last == .line(DiffLine(kind: .added, text: "b", oldNumber: nil, newNumber: 1)))
        let bare = UnifiedDiff("@@ -1 +1 @@\n-a\n+b").files
        #expect(bare.map(\.rows.count) == [3])
    }

    @Test func opensALargeFileInParts() {
        let file = UnifiedDiff("--- /dev/null\n+++ b/x\n@@ -0,0 +1,100000 @@\n" + String(repeating: "+a\n", count: 100_000)).files[0]
        #expect(file.addedCount == 100_000)
        #expect(file.pageCount == 501)
        #expect((0..<file.pageCount).flatMap { file.page($0) } == file.rows)
        #expect(file.page(501).isEmpty && file.page(-1).isEmpty)
    }

    @Test func cutAndWrongTextGivesNoError() {
        for end in diff.indices { _ = UnifiedDiff(String(diff[..<end])) }
        #expect(UnifiedDiff("").files.isEmpty)
        #expect(UnifiedDiff("no diff").files.isEmpty)
        let big = String(Int.max)
        #expect(UnifiedDiff("--- a/x\n+++ b/x\n@@ -\(big) +\(big) @@\n-a\n+b").files[0].rows.isEmpty)
        _ = UnifiedDiff("diff --git \"\ndiff --git \"\\\ndiff --git \ndiff --git a/ b/\n\\\n@@ @@")
    }

    @Test func gutterHasOneWidth() {
        let file = UnifiedDiff(diff).files[0]
        #expect(file.numberWidth == 2)
        let gutters = file.rows.compactMap { row -> String? in
            if case .line(let line) = row { line.gutter(numberWidth: file.numberWidth) } else { nil }
        }
        #expect(gutters.prefix(3).map { $0.replacing("\u{A0}", with: ".") } == [".1 .1 .", ".2 .. −", ".. .2 +"])
        #expect(gutters.allSatisfy { $0.count == 7 })
    }

    @Test func veryLongLineShowsItsStart() {
        let line = DiffLine(kind: .added, text: String(repeating: "a", count: 1_000_000), oldNumber: nil, newNumber: 1)
        #expect(line.shownText.filter { $0 != "\n" } == String(repeating: "a", count: 4000) + "…")
        // No line is wider than the system can draw.
        #expect(line.shownText.split(separator: "\n").allSatisfy { $0.count <= CodeTokenCache.longestLine })
        let hebrew = DiffLine(
            kind: .added, text: String(repeating: "\u{5D0}", count: 3000), oldNumber: nil, newNumber: 1)
        #expect(hebrew.shownText.unicodeScalars.count { $0 == "\u{5D0}" } == 3000)
    }
}
