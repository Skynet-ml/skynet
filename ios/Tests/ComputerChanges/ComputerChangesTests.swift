import Foundation
import SwiftUI
import Testing
import UIKit

@testable import Skynet

/// Answers each request when the test says so, so a test can change their order.
@MainActor
private final class FakeComputer: ComputerChangesReading {
    var files: [ComputerChangedFile] = []
    /// Files after the end of a cut list. The computer still gives their diffs.
    var unlisted: [ComputerChangedFile] = []
    var isCut = false
    var hidden = 0
    var texts: [String: String] = [:]
    var cutPaths: Set<String> = []
    var error: ComputerChangesError?
    var isKeyClosed = false
    /// The key closes before the list, not only before the diff.
    var isListClosed = false
    /// The paths whose diff waits for `release`.
    var held: Set<String> = []
    /// Each list waits for `releaseList`, with the files of its start.
    var holdsLists = false
    private var lists: [CheckedContinuation<Void, Never>] = []
    private(set) var diffRequests: [String] = []
    private var waiting: [String: [CheckedContinuation<Void, Never>]] = [:]

    func list(asks: Bool) async throws -> ComputerChangeList {
        if !asks, isListClosed { throw ComputerChangesError.keyClosed }
        let answer = ComputerChangeList(files: files, hidden: hidden, isCut: isCut)
        if holdsLists { await withCheckedContinuation { lists.append($0) } }
        if let error { throw error }
        return answer
    }

    func waitForLists(_ count: Int) async {
        while lists.count < count { await Task.yield() }
    }

    func releaseList(_ index: Int) { lists[index].resume() }

    func diff(_ path: String, asks: Bool) async throws -> ComputerFileDiff {
        if !asks, isKeyClosed { throw ComputerChangesError.keyClosed }
        diffRequests.append(path)
        let file = (files + unlisted).first { $0.path == path }
        if held.contains(path) { await withCheckedContinuation { waiting[path, default: []].append($0) } }
        if let error { throw error }
        guard let file else { throw ComputerChangesError.refused("not_found") }
        return ComputerFileDiff(file: file, text: texts[path] ?? "", isCut: cutPaths.contains(path))
    }

    func waitUntilHeld(_ path: String, times: Int = 1) async {
        while waiting[path, default: []].count < times { await Task.yield() }
    }

    /// Answers the oldest diff that waits.
    func release(_ path: String) {
        waiting[path]?.removeFirst().resume()
    }
}

/// The texts that the panel gave to the diff block, each change one time.
@MainActor
private final class DrawnDiffs {
    private(set) var texts: [String] = []

    func add(_ text: String) {
        if texts.last != text { texts.append(text) }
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

    /// The panel in a window: a rename has one more line than the other rows, and the diff block gets the text of
    /// each file that is not binary.
    @Test func thePanelDrawsARenameADeletionABinaryFileAndHebrewText() async throws {
        let hebrew = "@@ -0,0 +1 @@\n+שלום, world"
        computer.files = [
            file("new.py", .renamed, oldPath: "old.py"),
            file("gone.py", .deleted, added: 0, removed: 9),
            file("logo.png", .edited, added: 0, note: .binary),
            file("מסמכים/שלום.md", .added),
        ]
        computer.texts = [
            "new.py": "@@ -1 +1 @@", "gone.py": "@@ -1,9 +0,0 @@", "logo.png": "bytes", "מסמכים/שלום.md": hebrew,
        ]
        await changes.load()
        let drawn = DrawnDiffs()
        let window = try show(
            NavigationStack {
                ComputerChangesPanel(changes: changes, openFile: nil) { text in
                    ComputerDiffText(text: text).onAppear { drawn.add(text) }.onChange(of: text) { drawn.add($1) }
                }
            })
        defer { window.isHidden = true }

        #expect(await pushEventually { rowHeights(in: window).count == 4 })
        let heights = rowHeights(in: window)
        try #require(heights.count == 4)
        #expect(heights[0] > heights[1] + 8 && heights[0] > heights[2] + 8 && heights[0] > heights[3] + 8)

        await changes.open("new.py")
        #expect(await pushEventually { drawn.texts == ["@@ -1 +1 @@"] })
        await changes.openNext()
        #expect(await pushEventually { drawn.texts.last == "@@ -1,9 +0,0 @@" })
        await changes.openNext()
        #expect(changes.diff?.file.path == "logo.png")
        try await Task.sleep(for: .milliseconds(300))
        await changes.openNext()
        #expect(await pushEventually { drawn.texts.last == hebrew })
        #expect(drawn.texts == ["@@ -1 +1 @@", "@@ -1,9 +0,0 @@", hebrew])
    }

    /// A line starts at the left edge also in a right-to-left app, so its `+` is at the same place in each line.
    @Test func aHebrewLineStartsAtTheLeft() async throws {
        let window = try show(
            ComputerDiffText(text: "+שלום").environment(\.layoutDirection, .rightToLeft))
        defer { window.isHidden = true }
        #expect(await pushEventually { greenColumns(of: window) != nil })
        let green = try #require(greenColumns(of: window))
        #expect(green.lowerBound < 40 && green.upperBound < window.bounds.width / 2)
    }

    private func show(_ view: some View) throws -> UIWindow {
        let scene = try #require(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: view)
        window.makeKeyAndVisible()
        return window
    }

    private func collection(in view: UIView) -> UICollectionView? {
        (view as? UICollectionView) ?? view.subviews.lazy.compactMap(collection).first
    }

    private func sections(in window: UIWindow) -> Int {
        window.layoutIfNeeded()
        return collection(in: window)?.numberOfSections ?? 0
    }

    private func rowHeights(in window: UIWindow) -> [CGFloat] {
        window.layoutIfNeeded()
        guard let list = collection(in: window), list.numberOfSections > 0 else { return [] }
        return (0..<list.numberOfItems(inSection: 0)).compactMap {
            list.layoutAttributesForItem(at: IndexPath(item: $0, section: 0))?.frame.height
        }
    }

    /// The columns, in points, that have a pixel of an added line.
    private func greenColumns(of window: UIWindow) -> ClosedRange<CGFloat>? {
        let width = Int(window.bounds.width), height = Int(window.bounds.height)
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let image = UIGraphicsImageRenderer(bounds: window.bounds, format: format).image { _ in
            window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
        }
        guard let picture = image.cgImage else { return nil }
        pixels.withUnsafeMutableBytes { bytes in
            CGContext(
                data: bytes.baseAddress, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            )?.draw(picture, in: CGRect(x: 0, y: 0, width: width, height: height))
        }
        let columns = (0..<width * height).filter { index in
            let red = Int(pixels[index * 4]), green = Int(pixels[index * 4 + 1]), blue = Int(pixels[index * 4 + 2])
            return green > red + 50 && green > blue + 30
        }.map { CGFloat($0 % width) }
        guard let first = columns.min(), let last = columns.max() else { return nil }
        return first...last
    }

    @Test func saysWhenTheListOrADiffIsCut() async {
        computer.files = [file("a.py")]
        await changes.load()
        #expect(changes.list?.isCut == false)
        computer.isCut = true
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

    @Test func anOpenFileIsFollowedToItsNewName() async {
        computer.files = [file("a.py"), file("z.py")]
        await changes.load()
        await changes.open("a.py")
        computer.files = [file("z.py"), file("b.py", .renamed, oldPath: "a.py")]
        await changes.load()
        #expect(changes.openPath == "b.py" && changes.diff?.file.path == "b.py")
        #expect(changes.previousPath == "z.py")

        // The computer names the path before the chat, also after a second rename and after a deletion.
        computer.files = [file("c.py", .renamed, oldPath: "a.py")]
        await changes.load()
        #expect(changes.openPath == "c.py")
        computer.files = [file("a.py", .deleted)]
        await changes.load()
        #expect(changes.openPath == "a.py" && changes.diff?.file.change == .deleted)
    }

    @Test(arguments: [
        // Renamed to a private name, or deleted from the list.
        ([file("a.py")], [file("z.py")]),
        // The name that is open belongs to another file now, or did before.
        ([file("a.py", .added)], [file("d.py", .renamed, oldPath: "a.py")]),
        ([file("a.py", .renamed, oldPath: "x.py")], [file("d.py", .renamed, oldPath: "a.py")]),
        ([file("a.py", .renamed, oldPath: "x.py")], [file("x.py", .added)]),
    ])
    func anOpenFileThatLeavesTheListGoesAway(before: [ComputerChangedFile], after: [ComputerChangedFile]) async {
        computer.files = before
        await changes.load()
        await changes.open("a.py")
        #expect(changes.diff != nil)
        computer.files = after
        await changes.load()
        #expect(changes.diff == nil && changes.diffFailure == .notFound && changes.openPath == "a.py")
        await changes.load()
        #expect(changes.diffFailure == .notFound)

        computer.files = [file("a.py", added: 9)]
        await changes.load()
        #expect(changes.diffFailure == nil && changes.diff?.file.added == 9)
    }

    @Test func anOpenFileAfterTheEndOfACutListComesFromTheComputer() async {
        computer.files = [file("a.py")]
        await changes.load()
        await changes.open("a.py")
        computer.unlisted = [file("a.py", added: 4)]
        computer.files = [file("z.py")]
        computer.isCut = true
        await changes.load()
        #expect(changes.diff?.file.added == 4 && changes.diffFailure == nil)

        computer.unlisted = []
        await changes.load()
        #expect(changes.diff == nil && changes.diffFailure == .notFound)
    }

    @Test func aClosedKeyKeepsTheOpenDiffUntilAReadCanFollowIt() async {
        computer.files = [file("a.py")]
        computer.texts = ["a.py": "old", "b.py": "new"]
        await changes.load()
        await changes.open("a.py")

        computer.isKeyClosed = true
        computer.files = [ComputerChangedFile(path: "b.py", oldPath: "a.py", change: .renamed, added: 1, removed: 0)]
        await changes.load(asks: false)
        #expect(changes.list?.files.first?.path == "b.py")
        #expect(changes.openPath == "a.py" && changes.diff?.text == "old" && changes.diffFailure == nil)
        #expect(changes.isPaused)

        computer.isKeyClosed = false
        await changes.load(asks: false)
        #expect(changes.openPath == "b.py" && changes.diff?.text == "new" && !changes.isPaused)
    }

    @Test(arguments: [true, false])
    func anAnswerFromBeforeTheKeyClosedIsOld(staysClosed: Bool) async {
        computer.files = [file("a.py")]
        computer.holdsLists = true
        let first = Task { await changes.load() }
        await computer.waitForLists(1)
        computer.isListClosed = true
        await changes.load(asks: false)
        #expect(!changes.isPaused)
        computer.files = [file("b.py")]
        computer.holdsLists = false
        computer.isListClosed = staysClosed
        computer.releaseList(0)
        await first.value
        #expect(changes.isPaused == staysClosed)
        #expect(changes.list?.files.map(\.path) == [staysClosed ? "a.py" : "b.py"])
    }

    @Test func aFileThatOpensTheKeyBringsTheListUpToDate() async {
        computer.files = [file("a.py")]
        await changes.load()
        computer.isListClosed = true
        await changes.load(asks: false)
        #expect(changes.isPaused)
        computer.isListClosed = false
        computer.files = [file("a.py"), file("b.py")]
        await changes.open("a.py")
        #expect(!changes.isPaused && changes.list?.files.count == 2)
    }

    @Test(arguments: [false, true])
    func aReadAfterTheConnectionCameBackSaysOnlyThatTheKeyIsClosed(isRefused: Bool) async {
        await changes.load()
        computer.error = .connectionLost
        await changes.load()
        #expect(changes.listFailure == .offline && !changes.isPaused)
        computer.isListClosed = true
        await changes.load(asks: false)
        #expect(changes.isPaused && changes.listFailure == nil && changes.list != nil)

        computer.error = isRefused ? .refused("not_allowed") : .locked(.cancelled)
        await changes.load()
        #expect(!changes.isPaused && changes.list == nil && changes.listFailure != nil)
    }

    @Test func thePanelShowsOneMoreRowWhileItIsOld() async throws {
        let window = try show(NavigationStack { ComputerChangesPanel(changes: changes, openFile: nil) { Text($0) } })
        defer { window.isHidden = true }
        #expect(await pushEventually { rowHeights(in: window).count == 1 })
        #expect(sections(in: window) == 1)
        computer.isListClosed = true
        await changes.load(asks: false)
        #expect(await pushEventually { sections(in: window) == 2 })
        computer.isListClosed = false
        await changes.load()
        #expect(await pushEventually { sections(in: window) == 1 })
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

    @Test func aSlowListShowsAndNeverReplacesANewerOne() async {
        computer.holdsLists = true
        computer.files = [file("one.py")]
        let first = Task { await changes.load() }
        await computer.waitForLists(1)
        computer.files = [file("two.py")]
        let second = Task { await changes.load() }
        await computer.waitForLists(2)
        computer.files = [file("three.py")]
        let third = Task { await changes.load() }
        await computer.waitForLists(3)

        // A chat that changes all the time asks for a new list before the last one is here.
        computer.releaseList(0)
        await first.value
        #expect(changes.list?.files.map(\.path) == ["one.py"])
        computer.releaseList(2)
        await third.value
        computer.releaseList(1)
        await second.value
        #expect(changes.list?.files.map(\.path) == ["three.py"])
    }

    @Test func aSlowDiffShowsBeforeTheNextOne() async {
        computer.files = [file("a.py")]
        await changes.load()
        computer.held = ["a.py"]
        let first = Task { await changes.open("a.py") }
        await computer.waitUntilHeld("a.py")
        computer.files = [file("a.py", added: 2)]
        let second = Task { await changes.load() }
        await computer.waitUntilHeld("a.py", times: 2)

        computer.release("a.py")
        await first.value
        #expect(changes.diff?.file.added == 1)
        computer.release("a.py")
        await second.value
        #expect(changes.diff?.file.added == 2)
    }

    @Test func aRefusedListTakesTheFilesAway() async {
        computer.files = [file("a.py")]
        await changes.load()
        await changes.open("a.py")
        computer.error = .refused("not_allowed")
        await changes.load()
        #expect(changes.list == nil && changes.listFailure == .notAllowed)
        #expect(changes.diff == nil && changes.diffFailure == .notAllowed)

        computer.error = nil
        await changes.load()
        #expect(changes.listFailure == nil && changes.diffFailure == nil && changes.diff != nil)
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

    @Test(arguments: [UnlockFailure.cancelled, .noPasscode])
    func aClosedKeyTakesTheFilesAwayUntilThePersonOpensIt(reason: UnlockFailure) async {
        computer.files = [file("a.py")]
        await changes.load()
        await changes.open("a.py")
        computer.error = .locked(reason)
        await changes.load()
        #expect(changes.list == nil && changes.listFailure == .locked(reason))
        #expect(changes.diff == nil && changes.diffFailure == .locked(reason))

        // One "Unlock" on the open file brings the list back too.
        computer.error = nil
        await changes.tryDiffAgain()
        #expect(changes.list?.files == computer.files && changes.listFailure == nil)
        #expect(changes.diff?.file.path == "a.py" && changes.diffFailure == nil)
    }

    @Test func aDiffOfAWindowsFileHasNoMarkAtEachLine() {
        #expect(ComputerFileDiff.lines(of: "@@\r\n-\ta\r\n+b\u{2028}c\n") == ["@@", "-    a", "+b\u{2028}c", ""])
    }

    @Test func aClosedKeyShowsOnlyTheListWhenADiffNeedsIt() async {
        computer.files = [file("a.py"), file("b.py")]
        await changes.load()
        computer.error = .locked(.cancelled)
        await changes.open("a.py")
        #expect(changes.diff == nil && changes.diffFailure == .locked(.cancelled))
        #expect(changes.list?.files.count == 2 && changes.listFailure == nil)
    }
}
