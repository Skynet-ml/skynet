import Foundation
import Testing

@testable import Skynet

/// Acts as the computer: it gives pages and parts as the real handler does.
private actor FakeComputer: ComputerFileReading {
    struct File {
        var kind = ComputerFilePart.Kind.text
        var size: Int?
        var data = Data()
        var isCut = false
    }

    static let pageSize = 2
    static let partSize = 4

    private var folders: [String: [ComputerFileEntry]]
    private var files: [String: File]
    private var matches = ComputerFileMatches(paths: [], isCut: false)
    private var refusals: [any Error] = []
    private var isOff = false
    private var locksLater = false
    private var version = 1
    private var holds = false
    private var held: [CheckedContinuation<Void, Never>] = []
    private(set) var commands: [String] = []

    init(_ folders: [String: [ComputerFileEntry]] = [:], files: [String: File] = [:]) {
        self.folders = folders
        self.files = files
    }

    func refuse(_ errors: ComputerFileError...) { refusals = errors }
    func turnOff() { isOff = true }
    /// The commands that wait get their answer, and each later one finds a closed key.
    func lockAfterTheNextAnswer() { locksLater = true }
    func write(_ path: String, _ text: String) {
        files[path] = File(data: Data(text.utf8))
        version += 1
    }
    func find(_ paths: [String], isCut: Bool = false) { matches = .init(paths: paths, isCut: isCut) }
    func set(_ folder: String, _ entries: [ComputerFileEntry]) { folders[folder] = entries }

    /// Stops each command until `release()`.
    func hold() { holds = true }
    func release() {
        holds = false
        for continuation in held { continuation.resume() }
        held = []
    }
    func waitForHeld(_ count: Int) async throws {
        for _ in 0..<2000 where held.count < count { try await Task.sleep(for: .milliseconds(2)) }
        try #require(held.count == count)
    }

    func list(_ folderID: String, path: String, after: String?) async throws -> ComputerFilePage {
        try await run("list \(folderID) \(path) \(after ?? "-")")
        let entries = folders[path] ?? []
        let start = after.map { name in entries.firstIndex { $0.name == name }! + 1 } ?? 0
        let page = Array(entries[start...].prefix(Self.pageSize))
        return ComputerFilePage(entries: page, next: start + page.count < entries.count ? page.last?.name : nil)
    }

    func search(_ folderID: String, query: String) async throws -> ComputerFileMatches {
        try await run("search \(folderID) \(query)")
        return matches
    }

    func read(_ folderID: String, path: String, offset: Int, version: String?) async throws -> ComputerFilePart {
        try await run("read \(folderID) \(path) \(offset)")
        let now = "v\(self.version)"
        if let version, version != now { throw ComputerFileError.refused("changed") }
        guard let file = files[path] else { throw ComputerFileError.refused("not_found") }
        let data = Data(file.data.dropFirst(offset).prefix(Self.partSize))
        let end = offset + data.count
        return ComputerFilePart(
            kind: file.kind, size: file.size ?? file.data.count, version: now, data: data,
            next: end < file.data.count ? end : nil, isCut: file.isCut)
    }

    private func run(_ command: String) async throws {
        commands.append(command)
        if holds { await withCheckedContinuation { held.append($0) } }
        if isOff { throw ComputerFileError.refused("not_allowed") }
        if !refusals.isEmpty { throw refusals.removeFirst() }
        if locksLater {
            locksLater = false
            refusals = [ComputerFileError](repeating: .locked(.cancelled), count: 3)
        }
    }
}

private func folder(_ name: String) -> ComputerFileEntry { .init(name: name, isFolder: true) }
private func file(_ name: String) -> ComputerFileEntry { .init(name: name, isFolder: false) }

private let app = ComputerFileFolder(id: "f1", name: "app")
private let web = ComputerFileFolder(id: "f2", name: "web")

@MainActor
private func openModel(_ computer: FakeComputer, _ folders: [ComputerFileFolder] = [app]) async -> ComputerFilesModel {
    let model = ComputerFilesModel(computer: computer)
    model.update(folders: folders)
    await model.start()
    return model
}

@MainActor
@Suite struct ComputerFilesTreeTests {
    private func shape(_ model: ComputerFilesModel) -> [String] {
        model.rows.map { row in
            let indent = String(repeating: " ", count: row.depth)
            return switch row.kind {
            case .folder(let isOpen): "\(indent)\(isOpen ? "v" : ">") \(row.path)"
            case .file: "\(indent)\(row.path)"
            case .empty: "\(indent)empty"
            case .loading: "\(indent)loading"
            case .more: "\(indent)more"
            case .failed(let failure): "\(indent)\(failure)"
            }
        }
    }

    @Test func aFolderOpensInPages() async {
        let computer = FakeComputer([
            "": [folder("src"), file("a"), file("b")], "src": [folder("קבצים")], "src/קבצים": [],
        ])
        let model = await openModel(computer)
        #expect(shape(model) == ["> src", "a", "more"])
        await model.loadMore("")
        await model.toggle("src")
        await model.toggle("src/קבצים")
        #expect(shape(model) == ["v src", " v src/קבצים", "  empty", "a", "b"])
        #expect(Set(model.rows.map(\.id)).count == model.rows.count)

        await model.toggle("src")
        #expect(shape(model) == ["> src", "a", "b"])
        await model.toggle("src")
        #expect(await computer.commands == ["list f1  -", "list f1  a", "list f1 src -", "list f1 src/קבצים -"])
    }

    @Test func aNameThatComesTwoTimesIsOneRow() async {
        let computer = FakeComputer(["": [file("a"), file("b"), file("c")]])
        let model = await openModel(computer)
        // A new file moved `a` to the second page.
        await computer.set("", [file("0"), file("b"), file("a")])
        await model.loadMore("")
        #expect(shape(model) == ["a", "b"])
    }

    @Test func anErrorKeepsThePageAndOffersAnotherTry() async {
        let computer = FakeComputer(["": [file("a"), file("b"), file("c")]])
        let model = await openModel(computer)
        await computer.refuse(.connectionLost)
        await model.loadMore("")
        #expect(shape(model) == ["a", "b", "offline"])
        await model.loadMore("")
        #expect(shape(model) == ["a", "b", "c"])
    }

    @Test func aRefreshLoadsTheOpenFoldersAgain() async {
        let computer = FakeComputer(["": [folder("src")], "src": [file("a")]])
        let model = await openModel(computer)
        await model.toggle("src")
        await computer.set("src", [file("b")])
        await model.refresh()
        #expect(shape(model) == ["v src", " src/b"])
    }

    @Test func aClosedKeyStopsTheRefreshAndTheNextOneLoadsAll() async {
        let computer = FakeComputer([
            "": [folder("a"), folder("b")], "a": [file("1")], "b": [file("2")],
        ])
        let model = await openModel(computer)
        await model.toggle("a")
        await model.toggle("b")
        var count = await computer.commands.count
        await computer.refuse(.locked(.cancelled), .locked(.cancelled), .locked(.cancelled))
        await model.refresh()
        #expect(model.lock == .cancelled)
        #expect(await computer.commands.count == count + 1)

        // The key ends after the top folder is here.
        await computer.refuse()
        await computer.hold()
        let refresh = Task { await model.refresh() }
        try? await computer.waitForHeld(1)
        count = await computer.commands.count
        await computer.lockAfterTheNextAnswer()
        await computer.release()
        await refresh.value
        #expect(await computer.commands.count == count + 1)
        #expect(model.lock == nil)
        #expect(model.rows.map(\.kind) == [
            .folder(isOpen: true), .failed(.locked(.cancelled)), .folder(isOpen: true), .failed(.locked(.cancelled)),
        ])

        await computer.refuse()
        await model.refresh()
        #expect(shape(model) == ["v a", " a/1", "v b", " b/2"])
    }

    @Test func theTreeStartsOpenDownToTheFolderOfTheChat() async {
        let computer = FakeComputer([
            "": [folder("apps"), folder("lib")], "apps": [folder("web")], "apps/web": [file("a")],
        ])
        let model = ComputerFilesModel(computer: computer)
        model.update(folders: [app])
        // The chat comes after the limits.
        model.update(folders: [app], chatFolderID: "f1", chatFolderPath: "apps/web")
        #expect(await computer.commands.isEmpty)
        await model.start()
        #expect(shape(model) == ["v apps", " v apps/web", "  apps/web/a", "> lib"])
        // The person closed the folder, and a later update does not open it again.
        await model.toggle("apps")
        model.update(folders: [app], chatFolderID: "f1", chatFolderPath: "apps/web")
        #expect(shape(model) == ["> apps", "> lib"])

        let other = ComputerFilesModel(computer: computer)
        other.update(folders: [app], chatFolderID: "f2", chatFolderPath: "apps")
        await other.start()
        #expect(shape(other) == ["> apps", "> lib"])
    }

    @Test func anotherFolderDropsALateAnswer() async throws {
        let computer = FakeComputer(["": [file("a")]])
        await computer.hold()
        let model = ComputerFilesModel(computer: computer)
        model.update(folders: [app, web])
        let first = Task { await model.start() }
        try await computer.waitForHeld(1)
        let second = Task { await model.choose(web) }
        try await computer.waitForHeld(2)
        #expect(shape(model) == ["loading"])
        await computer.release()
        await first.value
        await second.value
        #expect(model.folder == web)
        #expect(shape(model) == ["a"])
    }
}

@MainActor
@Suite struct ComputerFilesSearchTests {
    @Test func aSearchGivesPathsAndSaysWhenThereAreMore() async {
        let computer = FakeComputer()
        let model = await openModel(computer)
        await computer.find(["src/קובץ.txt"], isCut: true)
        await model.find("  קובץ ")
        #expect(model.search == .found(.init(paths: ["src/קובץ.txt"], isCut: true)))
        #expect(await computer.commands.last == "search f1 קובץ")
        await model.find(" ")
        #expect(model.search == .none)
    }

    @Test func onlyTheLastSearchCounts() async throws {
        let computer = FakeComputer()
        let model = await openModel(computer)
        await computer.find(["a"])
        await computer.hold()
        let old = Task { await model.find("a") }
        try await computer.waitForHeld(1)
        #expect(model.search == .searching)
        await model.find("")
        await computer.release()
        await old.value
        #expect(model.search == .none)

        await computer.refuse(.connectionLost)
        await model.find("a")
        #expect(model.search == .failed(.offline))
    }
}

@MainActor
@Suite struct ComputerFileTests {
    @Test func aFileComesInPartsThatCutACharacter() async {
        let text = "שלום\r\nעולם\n\nx"
        let computer = FakeComputer(files: ["a.txt": .init(data: Data(text.utf8))])
        let model = await openModel(computer)
        await model.open("a.txt")
        #expect(model.file?.phase == .ready(.text(lines: ["שלום", "עולם", "", "x"], isCut: false)))
        #expect(model.file?.size == text.utf8.count)
        #expect(model.file?.name == "a.txt")
    }

    @Test func eachKindShowsWhatThePhoneHas() async {
        let computer = FakeComputer(files: [
            "empty": .init(),
            "large.log": .init(size: 9_000_000, data: Data("abc\nde".utf8), isCut: true),
            "a.png": .init(kind: .picture, data: Data([1, 2, 3, 4, 5])),
            "big.png": .init(kind: .picture, size: 6_000_000, isCut: true),
            "tool": .init(kind: .binary, size: 77),
        ])
        let model = await openModel(computer)
        let expected: [(String, ComputerFileContent, Int)] = [
            ("empty", .text(lines: [], isCut: false), 0),
            ("large.log", .text(lines: ["abc", "de"], isCut: true), 9_000_000),
            ("a.png", .picture(Data([1, 2, 3, 4, 5])), 5),
            ("big.png", .pictureTooLarge, 6_000_000),
            ("tool", .binary, 77),
        ]
        for (path, content, size) in expected {
            await model.open(path)
            #expect(model.file?.phase == .ready(content))
            #expect(model.file?.size == size)
        }
    }

    @Test func aLineFromADiffShowsTheSource() async {
        let computer = FakeComputer(files: ["docs/a.md": .init(data: Data("1\n2\n".utf8))])
        let model = await openModel(computer)
        await model.open("docs/a.md", line: 2)
        #expect(model.file?.shownLine == 2)
        #expect(model.file?.isLineMissing == false)
        #expect(model.file?.showsMarkdown == false)

        await model.open("docs/a.md", line: 3)
        #expect(model.file?.shownLine == nil)
        #expect(model.file?.isLineMissing == true)

        await model.open("docs/a.md")
        #expect(model.file?.isMarkdown == true)
        #expect(model.file?.showsMarkdown == true)
        model.showMarkdown(false)
        #expect(model.file?.showsMarkdown == false)
    }

    @Test func aFileThatChangesDuringTheReadStartsAgain() async throws {
        let computer = FakeComputer(files: ["a": .init(data: Data("old old".utf8))])
        let model = await openModel(computer)
        await computer.hold()
        let read = Task { await model.open("a") }
        try await computer.waitForHeld(1)
        await computer.refuse(.refused("changed"))
        await computer.write("a", "new new")
        await computer.release()
        await read.value
        #expect(model.file?.phase == .ready(.text(lines: ["new new"], isCut: false)))

        await computer.refuse(.refused("changed"), .refused("changed"))
        await model.open("a")
        #expect(model.file?.phase == .failed(.changed))
        await model.tryFileAgain()
        #expect(model.file?.phase == .ready(.text(lines: ["new new"], isCut: false)))
    }

    @Test(arguments: [
        (ComputerFileError.connectionLost, ComputerFileFailure.offline), (.refused("private"), .isPrivate),
        (.refused("not_found"), .notFound), (.refused("unreadable"), .unreadable), (.refused("new"), .other),
    ])
    func aRefusalSaysWhy(_ error: ComputerFileError, _ failure: ComputerFileFailure) async {
        let computer = FakeComputer()
        let model = await openModel(computer)
        await computer.refuse(error)
        await model.open("a")
        #expect(model.file?.phase == .failed(failure))
        #expect(failure.textKey.hasPrefix("mobile.computer_files.error."))
    }

    @Test func aClosedFileStaysClosed() async throws {
        let computer = FakeComputer(files: ["a": .init(data: Data("long text".utf8))])
        let model = await openModel(computer)
        await computer.hold()
        let read = Task { await model.open("a") }
        try await computer.waitForHeld(1)
        model.closeFile()
        await computer.release()
        await read.value
        #expect(model.file == nil)
        // The phone does not ask for the other parts.
        #expect(await computer.commands.filter { $0.hasPrefix("read") }.count == 1)
    }

    @Test(arguments: [
        ("src/main.py", "src/main.py", nil), ("src/main.py:12", "src/main.py", 12), ("a.py:12:5", "a.py", 12),
        ("./a.py#L7", "a.py", 7), ("a.py#L7-L9", "a.py", 7), ("src\\a.py:3", "src/a.py", 3),
        ("קבצים/קובץ.txt:4", "קבצים/קובץ.txt", 4), ("a.py:0", "a.py", nil),
        ("./Makefile", "Makefile", nil), ("./Makefile:3", "Makefile", 3), ("src/../a.py", "a.py", nil),
        ("src/./a.py", "src/a.py", nil),
    ] as [(String, String, Int?)])
    func aPathInAChatNamesAFile(_ text: String, _ path: String, _ line: Int?) {
        let reference = ComputerFileReference(text)
        #expect(reference?.path == path)
        #expect(reference?.line == line)
    }

    @Test(arguments: [
        ("src/a.py:3", "apps/web/src/a.py"), ("./Makefile", "apps/web/Makefile"), ("../a.py", "apps/a.py"),
        ("../../a.py", "a.py"), ("x/../../../a.py", "a.py"), ("../../../a.py", nil), ("../..", nil), ("main", nil),
        ("/etc/passwd", nil), ("~/a.py", nil), ("https://example.com/a.py", nil),
    ] as [(String, String?)])
    func aPathStartsInTheFolderOfTheChat(_ text: String, _ path: String?) {
        #expect(ComputerFileReference(text, below: "apps/web")?.path == path)
    }

    @Test(arguments: [
        "", "main", "https://example.com/a.py", "/etc/passwd", "C:\\a.py", "\\\\server\\a.py", "~/a.py", "../a.py",
        "src/../../a.py", "12:30", "src/", "./", "./../a", "src/..", "src/.",
    ])
    func anotherTextNamesNoFile(_ text: String) {
        #expect(ComputerFileReference(text) == nil)
    }
}

@MainActor
@Suite struct ComputerFilesPermissionTests {
    private func openedModel(_ computer: FakeComputer) async -> ComputerFilesModel {
        let model = await openModel(computer)
        await computer.find(["a"])
        await model.find("a")
        await model.open("a")
        return model
    }

    private func expectNothing(_ model: ComputerFilesModel) {
        #expect(model.wasTurnedOff)
        #expect(model.folder == nil)
        #expect(model.folders.isEmpty)
        #expect(model.file == nil)
        #expect(model.rows.isEmpty)
        #expect(model.search == .none)
    }

    @Test func theSwitchGoesOffWhileAFileIsOpen() async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("text".utf8))])
        let model = await openedModel(computer)
        #expect(model.file?.phase == .ready(.text(lines: ["text"], isCut: false)))
        model.update(folders: [])
        expectNothing(model)

        model.update(folders: [app])
        #expect(!model.wasTurnedOff && model.needsTree)
        await model.start()
        #expect(model.rows.map(\.path) == ["a"])
    }

    @Test(arguments: ["list", "search", "read"])
    func aRefusedCommandAlsoDropsEverything(_ command: String) async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("text".utf8))])
        let model = await openedModel(computer)
        await computer.turnOff()
        switch command {
        case "list": await model.refresh()
        case "search": await model.find("b")
        default: await model.tryFileAgain()
        }
        expectNothing(model)
    }

    @Test func theSwitchGoesOffBetweenTwoParts() async throws {
        let computer = FakeComputer(files: ["a": .init(data: Data("long text".utf8))])
        let model = await openModel(computer)
        await computer.hold()
        let read = Task { await model.open("a") }
        try await computer.waitForHeld(1)
        model.update(folders: [])
        await computer.release()
        await read.value
        expectNothing(model)
    }

    @Test func aClosedPanelReadsNothing() async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("text".utf8))])
        let model = ComputerFilesModel(computer: computer)
        model.update(folders: [app])
        #expect(model.needsTree && model.rows.isEmpty)
        // The file on top of the tree loads first.
        await model.open("a")
        await model.start()
        #expect(await computer.commands == ["read f1 a 0"])
        model.closeFile()
        await model.start()
        #expect(await computer.commands.last == "list f1  -")
        #expect(!model.needsTree)
    }

    @Test(arguments: [UnlockFailure.cancelled, .noPasscode])
    func aClosedKeyLocksThePanelUntilThePersonOpensIt(_ reason: UnlockFailure) async {
        let computer = FakeComputer(["": [file("a")]])
        let model = await openModel(computer)
        await computer.refuse(.locked(reason))
        await model.refresh()
        #expect(model.lock == reason)
        #expect(!model.rows.contains { $0.kind == .file })
        #expect(!model.needsTree && !model.wasTurnedOff)
        await model.refresh()
        #expect(model.lock == nil && model.rows.map(\.path) == ["a"])
    }

    @Test func aClosedKeyShowsAtTheFileAndTheSearch() async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("text".utf8))])
        let model = await openModel(computer)
        await computer.refuse(.locked(.cancelled), .locked(.cancelled))
        await model.find("a")
        await model.open("a")
        #expect(model.search == .failed(.locked(.cancelled)))
        #expect(model.file?.phase == .failed(.locked(.cancelled)))
        #expect(ComputerFileFailure.locked(.cancelled).tryAgainKey == "mobile.computers.locked.unlock")
        await model.tryFileAgain()
        #expect(model.file?.phase == .ready(.text(lines: ["text"], isCut: false)))
    }

    @Test func otherLimitsKeepTheOpenFile() async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("text".utf8))])
        let model = await openedModel(computer)
        model.update(folders: [web, app])
        #expect(model.file != nil)
        #expect(model.folder == app)
        model.update(folders: [web])
        #expect(model.file == nil)
        #expect(model.wasTurnedOff)
        // Another update is no choice of the person.
        model.update(folders: [web, app], chatFolderID: "f1")
        #expect(model.wasTurnedOff && model.folder == nil)
        await model.choose(web)
        #expect(!model.wasTurnedOff)
    }
    @Test func theFolderOfTheChatDoesNotReplaceAFolderInUse() async {
        let computer = FakeComputer(["": [file("a")]], files: ["a": .init(data: Data("1\n2\n".utf8))])
        let read = await openModel(computer, [app, web])
        read.update(folders: [app, web], chatFolderID: "f2")
        #expect(read.folder == app)

        let named = ComputerFilesModel(computer: computer)
        named.update(folders: [app, web])
        await named.open("a", in: "f1")
        #expect(named.file?.text == "1\n2")
        named.closeFile()
        #expect(named.file?.text == nil)
        named.update(folders: [app, web], chatFolderID: "f2")
        #expect(named.folder == app)
    }
}
