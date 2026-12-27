import Foundation
import Testing

@testable import Skynet

/// Answers each request when the test says so, so a test can change their order.
@MainActor
private final class FakeComputer: ComputerChangesReading {
    var files: [ComputerChangedFile] = []
    var fileCount: Int?
    var hidden = 0
    var texts: [String: String] = [:]
    var cutPaths: Set<String> = []
    var error: ComputerChangesError?
    /// The paths whose diff waits for `release`.
    var held: Set<String> = []
    private(set) var diffRequests: [String] = []
    private var waiting: [String: CheckedContinuation<Void, Never>] = [:]

    func list() async throws -> ComputerChangeList {
        if let error { throw error }
        return ComputerChangeList(files: files, fileCount: fileCount ?? files.count, hidden: hidden)
    }

    func diff(_ path: String) async throws -> ComputerFileDiff {
        diffRequests.append(path)
        let file = files.first { $0.path == path }
        if held.contains(path) { await withCheckedContinuation { waiting[path] = $0 } }
        if let error { throw error }
        guard let file else { throw ComputerChangesError.refused("not_found") }
        return ComputerFileDiff(file: file, text: texts[path] ?? "", isCut: cutPaths.contains(path))
    }

    func waitUntilHeld(_ path: String) async {
        while waiting[path] == nil { await Task.yield() }
    }

    func release(_ path: String) {
        held.remove(path)
        waiting.removeValue(forKey: path)?.resume()
    }
}

private func file(
    _ path: String, _ change: ComputerChangedFile.Change = .edited, oldPath: String? = nil, added: Int = 1,
    removed: Int = 0, note: ComputerChangedFile.Note? = nil
) -> ComputerChangedFile {
    ComputerChangedFile(
        path: path, oldPath: oldPath, change: change, added: added, removed: removed, note: note)
}

@MainActor
@Suite struct ComputerChangesTests {
    private let computer = FakeComputer()
    private let changes: ComputerChanges

    init() {
        changes = ComputerChanges(reader: computer)
    }

    @Test func goesToTheNextAndPreviousFile() async {
        computer.files = [file("a.py"), file("b.py"), file("c.py")]
        await changes.load()
        #expect(changes.nextPath == nil && changes.previousPath == nil)

        await changes.open("a.py")
        #expect(changes.previousPath == nil && changes.nextPath == "b.py")
        await changes.openPrevious()
        #expect(changes.openPath == "a.py")
        await changes.openNext()
        await changes.openNext()
        #expect(changes.openPath == "c.py" && changes.diff?.file.path == "c.py")
        #expect(changes.nextPath == nil && changes.previousPath == "b.py")
        await changes.openNext()
        #expect(changes.openPath == "c.py")
        #expect(computer.diffRequests == ["a.py", "b.py", "c.py"])
    }

    @Test func keepsARenameADeletionABinaryFileAndHebrewText() async {
        let hebrew = "@@ -0,0 +1 @@\n+שלום, world"
        computer.files = [
            file("new.py", .renamed, oldPath: "old.py"),
            file("gone.py", .deleted, added: 0, removed: 9),
            file("logo.png", .edited, added: 0, note: .binary),
            file("מסמכים/שלום.md", .added),
        ]
        computer.texts = ["gone.py": "@@ -1,9 +0,0 @@", "מסמכים/שלום.md": hebrew]
        await changes.load()
        #expect(changes.list?.files == computer.files)

        await changes.open("new.py")
        #expect(changes.diff?.file.oldPath == "old.py" && changes.diff?.file.change == .renamed)
        await changes.openNext()
        #expect(changes.diff?.file.change == .deleted && changes.diff?.file.removed == 9)
        await changes.openNext()
        #expect(changes.diff?.file.note == .binary && changes.diff?.text == "")
        await changes.openNext()
        #expect(changes.diff?.text == hebrew)
    }

    @Test func saysWhenTheListOrADiffIsCut() async {
        computer.files = [file("a.py")]
        await changes.load()
        #expect(changes.list?.isCut == false)
        computer.fileCount = 301
        computer.hidden = 2
        computer.cutPaths = ["a.py"]
        await changes.load()
        await changes.open("a.py")

        #expect(changes.list?.isCut == true && changes.list?.hidden == 2)
        #expect(changes.diff?.isCut == true)
    }

    @Test func aLateAnswerDoesNotReplaceTheOpenFile() async {
        computer.files = [file("a.py"), file("b.py")]
        await changes.load()
        computer.held = ["a.py"]
        let first = Task { await changes.open("a.py") }
        await computer.waitUntilHeld("a.py")
        #expect(changes.diff == nil && changes.openPath == "a.py")
        await changes.openNext()
        computer.release("a.py")
        await first.value

        #expect(changes.openPath == "b.py" && changes.diff?.file.path == "b.py")
    }

    @Test func aClosedDiffStaysClosed() async {
        computer.files = [file("a.py")]
        await changes.load()
        computer.held = ["a.py"]
        let first = Task { await changes.open("a.py") }
        await computer.waitUntilHeld("a.py")
        changes.close()
        computer.release("a.py")
        await first.value

        #expect(changes.openPath == nil && changes.diff == nil)
    }

    @Test func anOpenDiffFollowsItsFileDuringATurn() async {
        computer.files = [file("a.py"), file("b.py")]
        await changes.load()
        await changes.open("a.py")
        computer.files[1].added = 5
        await changes.load()
        #expect(computer.diffRequests == ["a.py"])

        computer.files[0].added = 7
        computer.texts["a.py"] = "new"
        await changes.load()
        #expect(computer.diffRequests == ["a.py", "a.py"])
        #expect(changes.diff?.text == "new" && changes.diff?.file.added == 7)
    }

    @Test func offlineKeepsWhatIsOnTheScreen() async {
        computer.files = [file("a.py"), file("b.py")]
        await changes.load()
        await changes.open("a.py")
        computer.error = .connectionLost
        await changes.load()
        await changes.tryDiffAgain()
        #expect(changes.listFailure == .offline && changes.list?.files.count == 2)
        #expect(changes.diffFailure == .offline && changes.diff?.file.path == "a.py")

        await changes.openNext()
        #expect(changes.diff == nil && changes.diffFailure == .offline)
        computer.error = nil
        await changes.load()
        #expect(changes.listFailure == nil && changes.diffFailure == nil)
        #expect(changes.diff?.file.path == "b.py")
    }

    @Test(arguments: [
        ("not_allowed", ComputerChanges.Failure.notAllowed), ("not_found", .notFound), ("new_code", .other),
    ])
    func aRefusedFileGoesAway(code: String, failure: ComputerChanges.Failure) async {
        computer.files = [file("a.py")]
        await changes.load()
        await changes.open("a.py")
        computer.error = .refused(code)
        await changes.tryDiffAgain()

        #expect(changes.diffFailure == failure && changes.diff == nil)
    }

    @Test func aHiddenDirectionCharacterShowsAsAMark() {
        #expect(ComputerText.path("src/שלום.md") == "\u{2066}src/שלום.md\u{2069}")
        #expect(ComputerText.path("a\u{202E}yp.exe") == "\u{2066}a\u{FFFD}yp.exe\u{2069}")
        #expect(ComputerText.name("בדיקות\u{2069}\n") == "\u{2068}בדיקות\u{FFFD}\u{FFFD}\u{2069}")
    }
}
