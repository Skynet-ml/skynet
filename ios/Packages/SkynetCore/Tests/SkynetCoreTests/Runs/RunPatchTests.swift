import Foundation
import Testing

@testable import SkynetCore

struct RunPatchTests {
    private func only(_ patch: String) throws -> RunFileChange {
        let changes = RunPatch.parse(patch)
        #expect(changes.count == 1)
        return try #require(changes.first)
    }

    @Test func appliesAChange() throws {
        let change = try only(
            "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,3 +1,4 @@\n a\n-b\n+B\n+B2\n c\n@@ -6 +7 @@\n-f\n+F\n")
        #expect(RunPatch.apply(change, to: "a\nb\nc\nd\ne\nf\ng\n") == "a\nB\nB2\nc\nd\ne\nF\ng\n")
        #expect(RunPatch.apply(change, to: "a\nX\nc\n") == nil)
        #expect((change.addedCount, change.removedCount) == (3, 2))
    }

    @Test func keepsWindowsLineEnds() throws {
        let change = try only("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n a\r\n-b\r\n+c\r\n")
        #expect(RunPatch.apply(change, to: "a\r\nb\r\n") == "a\r\nc\r\n")
    }

    @Test func followsTheLastNewline() throws {
        let removed = try only(
            "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file\n")
        #expect(RunPatch.apply(removed, to: "a\n") == "b")
        let added = try only(
            "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+b\n")
        #expect(RunPatch.apply(added, to: "a") == "b\n")
    }

    @Test func readsRenamesDeletesAndBinaries() throws {
        let changes = RunPatch.parse(
            """
            diff --git a/old name.txt b/new name.txt
            similarity index 100%
            rename from old name.txt
            rename to new name.txt
            diff --git a/gone b/gone
            deleted file mode 100644
            --- a/gone
            +++ /dev/null
            @@ -1 +0,0 @@
            -x
            diff --git a/pic b/pic
            GIT binary patch
            literal 1
            diff --git "a/\\327\\251.txt" "b/\\327\\251.txt"
            new file mode 100644
            """)
        #expect(changes.map(\.path) == ["new name.txt", "gone", "pic", "ש.txt"])
        #expect(changes.map(\.kind) == [.renamed, .deleted, .modified, .added])
        #expect(changes[0].oldPath == "old name.txt")
        #expect(changes[2].isBinary)
        #expect(RunPatch.apply(changes[1], to: "x\n") == "")
    }

    @Test func aLineThatLooksLikeAHeaderStaysInItsHunk() throws {
        let change = try only("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,1 +1,1 @@\n--- a/x\n+++ b/y\n")
        #expect(change.path == "f")
        #expect(change.hunks[0].lines == ["--- a/x", "+++ b/y"])
        #expect(change.unifiedDiff == "--- \"a/f\"\n+++ \"b/f\"\n@@ -1,1 +1,1 @@\n--- a/x\n+++ b/y")
    }

    @Test func theDiffOfOneFileNamesItsFile() throws {
        let headers = try [
            "new file mode 100644\n--- /dev/null\n+++ b/f",
            "deleted file mode 100644\n--- a/f\n+++ /dev/null",
            "rename from f\nrename to g",
            "Binary files a/f and b/f differ",
        ].map { try only("diff --git a/f b/f\n\($0)\n").unifiedDiff }
        #expect(headers == [
            "--- /dev/null\n+++ \"b/f\"", "--- \"a/f\"\n+++ /dev/null", "--- \"a/f\"\n+++ \"b/g\"",
            "--- \"a/f\"\n+++ \"b/f\"\nBinary files differ",
        ])
    }

    @Test(arguments: ["a b\tc", "ש/קובץ.txt", #"q"\#u{5C}.txt"#, "line\nend", "x\u{7F}"])
    func aDiffReadsBackWithItsPath(path: String) throws {
        let quoted = RunPatch.quote("b/" + path)
        #expect(RunPatch.unquote(quoted) == "b/" + path)
        #expect(!quoted.contains("\n") && !quoted.contains("\t"))
        let change = try only("diff --git \(RunPatch.quote("a/" + path)) \(quoted)\nnew file mode 100644\n--- /dev/null\n+++ \(quoted)\n@@ -0,0 +1 @@\n+x\n")
        #expect(RunPatch.parse("diff --git \(quoted) \(quoted)\n" + change.unifiedDiff).map(\.path) == [path])
    }

    @Test func aCutPatchDoesNotCrash() {
        guard case .changes = RunsBestSample.best else {
            Issue.record("the sample has no changes")
            return
        }
        for length in 0...RunsBestSample.patch.count { _ = RunPatch.parse(String(RunsBestSample.patch.prefix(length))) }
    }

    @Test func theVersionsFiles() throws {
        let changes = RunPatch.parse(
            RunsBestSample.patch + "diff --git a/gone b/gone\ndeleted file mode 100644\n--- a/gone\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n")
        let tree = runsJSON(
            #"{"entries":[{"path":"app","type":"dir"},{"path":"app/main.py","type":"file"},{"path":"gone","type":"file"},{"path":"a.txt","type":"file"}],"truncated":false}"#
        )
        let files = try RunFiles(tree: tree, changes: changes)
        #expect(files.files.map(\.path) == ["a.txt", "app/main.py", "notes.md"])
        #expect(files.files.map { $0.change != nil } == [false, true, true])
        #expect(files.isComplete)
        #expect(!RunFiles(changes: changes).isComplete)
    }
}

enum RunsBestSample {
    static var result: RunJSON { runsJSON(RunFixtures.detail)["blackbox_result"] }
    static let patch = result["best_candidate"].string!
    static let best = RunResult(result)!.best
}
