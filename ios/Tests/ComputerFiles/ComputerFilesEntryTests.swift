import CoreGraphics
import Foundation
import ImageIO
import SkynetUI
import Testing

@testable import Skynet
@testable import SkynetCore

/// Answers each command as the bridge of the computer does.
private actor FakeRelay: ComputerRelay {
    private(set) var sent: [RemoteCommand] = []
    private var failure: RelayFailure?
    private var answers: [String] = []

    func fail(_ failure: RelayFailure?) { self.failure = failure }
    func answer(_ texts: String...) { answers = texts }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        sent.append(command)
        if let failure { throw failure }
        return Data((answers.isEmpty ? "" : answers.removeFirst()).utf8)
    }

    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }
}

@MainActor
@Suite struct ComputerFilesEntryTests {
    private let world = World()
    private let relay = FakeRelay()
    private let panels: ComputerPanels

    init() {
        panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true))
        allow(folders: ["f1"])
    }

    private func allow(folders: [String]) {
        panels.update(
            policy: ComputerPolicy(
                highestMode: .supervised, supportedGroups: [.files], allowedGroups: [.files],
                folders: folders.map { .init(id: $0, name: $0) }))
    }

    private func entry() throws -> ComputerFilesEntry {
        try #require(panels.entry(.files) as? ComputerFilesEntry)
    }

    @Test func thePanelHasTheApprovedFoldersAndAsksNothingWhileItIsClosed() throws {
        panels.update(connection: .connected)
        let model = try entry().model
        #expect(model.folders == [ComputerFileFolder(id: "f1", name: "f1")])
        #expect(model.folder?.id == "f1" && model.needsTree)
        allow(folders: ["f2"])
        #expect(model.folder == nil && model.wasTurnedOff)
        #expect(world.key.questions == 0)
    }

    @Test func aCancelLocksThePanelAndOneAnswerOpensAllReads() async throws {
        let model = try entry().model
        await model.start()
        #expect(model.rows.map(\.kind) == [.failed(.offline)] && world.key.questions == 0)

        panels.update(connection: .connected)
        world.key.error = .cancelled
        await model.refresh()
        #expect(model.lock == .cancelled && world.key.questions == 1)

        #expect(await relay.sent.isEmpty)

        world.key.error = nil
        await relay.answer(#"{"entries":[]}"#, #"{"paths":["a"],"truncated":false}"#, Self.part("a", size: 1))
        await model.refresh()
        await model.find("a")
        await model.open("a")
        #expect(world.key.questions == 2 && model.lock == nil)
        #expect(await relay.sent.map(\.type) == [.filesList, .filesSearch, .filesRead])
    }

    @Test func aFolderThatGoesAwayDuringFaceIDIsNotRead() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        world.key.during = { allow(folders: ["f2"]) }
        await model.start()
        #expect(model.wasTurnedOff && model.rows.isEmpty)
    }

    @Test func aPathOfAnotherPanelOpensItsFile() async throws {
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1", folderPath: ""))
        let model = try entry().model
        panels.context.open(.files, item: "src/main.py:12")
        #expect(panels.current == .files)
        await eventually("the file opens") { model.file?.path == "src/main.py" }
        #expect(model.file?.line == 12)
        model.closeFile()
        panels.context.open(.files, item: "https://example.com/a.py")
        #expect(model.file == nil)
    }

    /// The approved folder is `code`, and the chat works in `code/app`.
    @Test func aPathStartsInTheFolderThatTheChatWorksIn() async throws {
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1", folderPath: "app"))
        let model = try entry().model
        panels.context.open(.files, item: "src/main.py:12")
        await eventually("the file opens") { model.file?.path == "app/src/main.py" }
        #expect(model.file?.line == 12)
        panels.context.open(.files, item: "../lib/a.py")
        await eventually("the file opens") { model.file?.path == "lib/a.py" }
        panels.context.open(.files, item: "src/main.py", in: "f1")
        await eventually("the file opens") { model.file?.path == "src/main.py" }
        model.closeFile()
        panels.context.open(.files, item: "../../a.py")
        for _ in 0..<20 { await Task.yield() }
        #expect(model.file == nil)
    }

    @Test func aPathOfAnOlderComputerOpensNoFile() async throws {
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1"))
        #expect(panels.answerFolder == nil)
        panels.context.open(.files, item: "src/main.py")
        for _ in 0..<20 { await Task.yield() }
        #expect(panels.current == .files)
        #expect(try entry().model.file == nil)
    }

    @Test func aCancelAsksOneTimeForAllOpenFolders() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.answer(
            #"{"entries":[{"name":"a","kind":"folder"},{"name":"b","kind":"folder"}]}"#, #"{"entries":[]}"#,
            #"{"entries":[]}"#)
        await model.start()
        await model.toggle("a")
        await model.toggle("b")
        world.unlock.lock()
        world.key.error = .cancelled
        let questions = world.key.questions
        await model.refresh()
        #expect(world.key.questions == questions + 1 && model.lock == .cancelled)
    }

    @Test func aPathOpensInTheFolderOfItsChat() async throws {
        allow(folders: ["f1", "f2"])
        let model = try entry().model
        #expect(model.folder?.id == "f1")
        panels.context.open(.files, item: "src/main.py", in: "f2")
        await eventually("the file opens") { model.file?.path == "src/main.py" }
        #expect(model.folder?.id == "f2")
        panels.context.open(.files, item: "src/other.py", in: "f3")
        #expect(model.file?.path == "src/main.py")
    }

    @Test func thePanelStartsInTheFolderOfItsChat() throws {
        allow(folders: ["f1", "f2"])
        let model = try entry().model
        #expect(model.folder?.id == "f1")
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f2"))
        #expect(model.folder?.id == "f2")
        // The computer does not allow the folder of this chat.
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f3"))
        allow(folders: ["f1"])
        allow(folders: ["f1", "f4"])
        #expect(model.folder == nil && model.wasTurnedOff)
        allow(folders: [])
        allow(folders: ["f1", "f4"])
        #expect(model.folder?.id == "f1")
    }

    private static func part(
        _ data: String, kind: String = "text", size: Int, next: Int? = nil, cut: Bool = false
    ) -> String {
        part(Data(data.utf8), kind: kind, size: size, next: next, cut: cut)
    }

    /// The computer sends base64url without padding.
    private static func part(_ data: Data, kind: String, size: Int, next: Int? = nil, cut: Bool = false) -> String {
        let text = data.base64EncodedString().replacing("+", with: "-").replacing("/", with: "_").replacing("=", with: "")
        let more = next.map { #","next":\#($0)"# } ?? ""
        return #"{"kind":"\#(kind)","size":\#(size),"version":"v1","data":"\#(text)","cut":\#(cut)\#(more)}"#
    }

    private func bodies() async throws -> [NSDictionary] {
        try await relay.sent.map { try #require(try JSONSerialization.jsonObject(with: $0.body) as? NSDictionary) }
    }

    @Test func theTreeOfTheComputerShows() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.answer(
            #"{"entries":[{"name":"src","kind":"folder"},{"name":"א.md","kind":"file"}],"next":"n1"}"#,
            #"{"entries":[{"name":"z.py","kind":"file"}]}"#)
        await model.start()
        let link = try #require(model.rows.last)
        #expect(link.kind == .more)
        await model.loadMore(link.path)
        #expect(model.rows.map(\.path) == ["src", "א.md", "z.py"])
        #expect(try await bodies() == [["folder_id": "f1"], ["folder_id": "f1", "after": "n1"]])
    }

    @Test func aSearchSendsOnlyTheLengthThatTheContractTakes() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.answer(#"{"paths":["src/a.py"],"truncated":true}"#)
        await model.find(String(repeating: "a", count: 300))
        #expect(model.search == .found(ComputerFileMatches(paths: ["src/a.py"], isCut: true)))
        #expect(try await bodies() == [["folder_id": "f1", "query": String(repeating: "a", count: 256)]])
    }

    @Test func aFileComesInPartsThatCanCutACharacter() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        let text = Data("שלום ??>>\n".utf8)
        await relay.answer(
            Self.part(text.prefix(3), kind: "text", size: text.count, next: 3),
            Self.part(text.dropFirst(3), kind: "text", size: text.count))
        await model.open("a.txt", line: 1)
        #expect(model.file?.phase == .ready(.text(lines: ["שלום ??>>"], isCut: false)))
        #expect(
            try await bodies() == [
                ["folder_id": "f1", "path": "a.txt", "offset": 0],
                ["folder_id": "f1", "path": "a.txt", "offset": 3, "version": "v1"],
            ])
    }

    @Test func aPictureAndABinaryFileKeepTheirKind() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.answer(
            Self.part("png", kind: "image", size: 3), Self.part("", kind: "image", size: 9_000_000, cut: true),
            Self.part("", kind: "other", size: 7))
        await model.open("a.png")
        #expect(model.file?.phase == .ready(.picture(Data("png".utf8))))
        await model.open("b.png")
        #expect(model.file?.phase == .ready(.pictureTooLarge))
        await model.open("c.bin")
        #expect(model.file?.phase == .ready(.binary) && model.file?.size == 7)
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "not_allowed", reason: "private"), ComputerFileFailure.isPrivate),
        (.refused(code: "not_found"), .notFound), (.refused(code: "failed", reason: "changed"), .changed),
        (.refused(code: "failed", reason: "unreadable"), .unreadable), (.refused(code: "limit"), .other),
        (.refused(code: "not_allowed", reason: "busy"), .busy),
        (.answerLost, .offline), (.locked, .locked(.cancelled)),
    ])
    func aRefusedReadSaysWhy(_ failure: RelayFailure, _ shown: ComputerFileFailure) async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.fail(failure)
        await model.open("a.txt")
        #expect(model.file?.phase == .failed(shown))
        #expect(model.folder?.id == "f1" && !model.wasTurnedOff)
    }

    @Test func anAnswerThatNobodyCanReadIsAFailure() async throws {
        panels.update(connection: .connected)
        let model = try entry().model
        await relay.answer("{}")
        await model.open("a.txt")
        #expect(model.file?.phase == .failed(.other))
        await relay.answer(#"{"kind":"text","size":1,"version":"v","data":"*","cut":false}"#)
        await model.open("b.txt")
        #expect(model.file?.phase == .failed(.other))
    }

    @Test func aPathOpensOnlyWhenTheFolderOfTheChatIsAllowed() {
        #expect(panels.answerFolder == nil)
        panels.update(status: ComputerChatStatus(mode: .supervised, folderID: "f1", folderPath: "app"))
        #expect(panels.answerFolder == "app")
        allow(folders: ["f2"])
        #expect(panels.answerFolder == nil)
    }

    @Test(arguments: [
        ("See `src/main.py:12` and lib/a.ts, or `Makefile`.", ["src/main.py:12", "lib/a.ts"]),
        ("- `a.py` and `a.py`", ["a.py"]),
        ("This and/or that, e.g. https://example.com/a.py", []),
        ("`/etc/passwd`, `../a.py` and `git add a.py`", []),
        ("ערכתי את `src/שלום.py`", ["src/שלום.py"]),
    ])
    func anAnswerNamesItsFiles(_ text: String, _ names: [String]) {
        #expect(MarkdownDocument(text).blocks.flatMap { ComputerFileReference.names(in: $0, below: "") } == names)
    }

    @Test func anAnswerNamesNoFileOutsideTheApprovedFolder() {
        let text = "See `../lib/a.py`, `../../a.py`, main.py and e.g. this and/or that."
        #expect(
            MarkdownDocument(text).blocks.flatMap { ComputerFileReference.names(in: $0, below: "app") }
                == ["../lib/a.py"])
    }

    @Test func colorsKeepTheTextOfEachLine() async {
        let lines = ["/* a", "b */ let x = \"שלום\"", "", "// end"]
        let code = ComputerFileCode(lines: lines, language: "swift", shownLine: nil)
        let pieces = await ComputerFileText.pieces(of: code)
        #expect(pieces.map { $0.map(\.text).joined() } == lines)
        #expect(pieces[1].first?.kind == .comment)
    }
    @Test func aVeryLongLineShowsInPartsWithAllItsText() async throws {
        let family = "\u{1F468}\u{200D}\u{1F469}\u{200D}\u{1F467}"
        let long = "let x = \"" + String(repeating: "שלום a" + family, count: 3000) + "\" // end"
        let accents = "e" + String(repeating: "\u{301}", count: 5000)
        let lines = ["a", long, "", accents, "b"]
        let code = ComputerFileCode(lines: lines, language: "swift", shownLine: nil)
        let plain = await ComputerFileText.rows(of: code)
        let colored = await ComputerFileText.rows(of: code, pieces: ComputerFileText.pieces(of: code))
        for rows in [plain, colored] {
            let texts = rows.map { $0.pieces.map(\.text).joined() }
            #expect(texts.allSatisfy { $0.unicodeScalars.count <= ComputerFileText.rowLength })
            for (index, line) in lines.enumerated() {
                #expect(zip(rows, texts).filter { $0.0.line == index + 1 }.map(\.1).joined() == line)
            }
            #expect(rows.filter(\.isStart).map(\.line) == [1, 2, 3, 4, 5])
            // No row starts or ends inside an emoji.
            let parts = zip(rows, texts).filter { $0.0.line == 2 }.map(\.1)
            #expect(parts.map(\.count).reduce(0, +) == long.count)
        }
        // The colors come later, and the lines must not move then.
        #expect(plain.map { $0.pieces.map(\.text).joined() } == colored.map { $0.pieces.map(\.text).joined() })
        #expect(colored.last { $0.line == 2 }?.pieces.last?.kind == .comment)
    }

    private func png(width: Int, height: Int) throws -> Data {
        let space = try #require(CGColorSpace(name: CGColorSpace.genericGrayGamma2_2))
        let image = try #require(
            CGContext(
                data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                bitmapInfo: CGImageAlphaInfo.none.rawValue)?.makeImage())
        let data = NSMutableData()
        let file = try #require(
            CGImageDestinationCreateWithData(data as CFMutableData, "public.png" as CFString, 1, nil))
        CGImageDestinationAddImage(file, image, nil)
        #expect(CGImageDestinationFinalize(file))
        return data as Data
    }

    @Test func aPictureShowsInASizeThatThePhoneCanHold() async throws {
        guard case .picture(let small) = await ComputerFilePicture.read(try png(width: 40, height: 20)) else {
            Issue.record("no picture")
            return
        }
        #expect(small.width == 40 && small.height == 20)
        guard case .picture(let large) = await ComputerFilePicture.read(try png(width: 6000, height: 2000)) else {
            Issue.record("no picture")
            return
        }
        #expect(large.width == 3000 && large.height == 1000)
    }

    @Test func aSmallFileWithAHugePictureIsRefused() async throws {
        let data = try png(width: 10_000, height: 6_000)
        #expect(data.count < ComputerFileLimits.pictureBytes)
        #expect(await ComputerFilePicture.read(data) == .tooLarge)
        #expect(await ComputerFilePicture.read(Data("png".utf8)) == .unreadable)
    }
}
