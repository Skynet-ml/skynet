import Foundation
import SkynetCore
import Testing

@testable import Skynet

/// A keychain that can stop to write.
private final class WeakItem: TokenStore, @unchecked Sendable {
    var data: Data?
    var isBroken = false
    func load() throws -> Data? { data }
    func save(_ data: Data) throws {
        if isBroken { throw CocoaError(.fileWriteUnknown) }
        self.data = data
    }
    func clear() throws {
        if isBroken { throw CocoaError(.fileWriteUnknown) }
        data = nil
    }
}

@MainActor
final class UnansweredCommandsTests {
    private let folder = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
    private let world = World()
    private var time = Date.now
    private var status = ComputerChatStatus(mode: .supervised, turnID: "t1")

    deinit { try? FileManager.default.removeItem(at: folder) }

    /// A new start of the app.
    private func store(_ account: String = "a@example.com") -> UnansweredCommands {
        UnansweredCommands(account: account, folder: folder, now: { [unowned self] in time })
    }

    private var files: [URL] {
        (try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? []
    }

    /// Keeps a text with a lost answer.
    @discardableResult
    private func keep(
        _ text: String = "a", mediaIDs: [String] = [], computer: SavedComputer = World.studio
    ) throws -> RemoteCommand {
        let message = ComputerChatText(text, mediaIDs: mediaIDs)
        let command = try ComputerChatEncoder(chatID: "chat").command(for: .send(message))
        let store = store()
        store.open(computer)
        store.begin(command, message, for: computer, chatID: "chat")
        store.end(command.id)
        return command
    }

    private func texts(_ store: UnansweredCommands, _ computer: SavedComputer = World.studio) -> [String] {
        store.open(computer)
        return store.waiting(for: computer, chatID: "chat").map(\.text)
    }

    /// The id, the body and all other parts of a command.
    private func content(_ command: RemoteCommand) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return try encoder.encode(command)
    }

    /// Opens the chat after a new start of the app.
    private func open(_ store: UnansweredCommands, link: FakeChatLink) async -> ComputerChatModel<[String]> {
        let model = ComputerChatModel(
            computer: World.studio, chatID: "chat", title: "Fix", link: link, unlock: world.unlock, hasConsent: true,
            unanswered: store)
        model.open()
        await eventually("open") { link.opens == 1 }
        await connect(model, link)
        return model
    }

    private func connect(_ model: ComputerChatModel<[String]>, _ link: FakeChatLink) async {
        link.state.continuation.yield(.connected)
        link.policy.continuation.yield(
            ComputerPolicy(highestMode: .supervised, supportedGroups: [.chats], allowedGroups: [.chats]))
        await snapshot(model, link)
    }

    /// The new content after a lost answer.
    private func snapshot(_ model: ComputerChatModel<[String]>, _ link: FakeChatLink) async {
        link.write(["hello"], status)
        await eventually("content") { model.obstacle == nil }
    }

    // MARK: Store

    @Test func aTextIsThereAfterARestartWithTheSameCommand() throws {
        let command = try keep()
        let store = store()
        store.open(World.studio)
        let entry = try #require(store.waiting(for: World.studio, chatID: "chat").first)
        #expect(entry.id == command.id)
        #expect(try content(entry.command) == content(command))
        #expect(entry.text == "a")
        #expect(store.waiting(for: World.studio, chatID: "other").isEmpty)
        #expect(try folder.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
    }

    @Test func aTextIsOnlyForItsAccountComputerAndPairing() throws {
        try keep()
        let laptop = SavedComputer(id: "c2", name: "Laptop", keys: World.studio.keys)
        #expect(texts(store(), laptop).isEmpty)
        #expect(texts(store()) == ["a"])
        let again = SavedComputer(id: World.studio.id, name: "Studio", keys: Data([2]))
        #expect(texts(store(), again).isEmpty)
        #expect(files.isEmpty)
        try keep()
        _ = store("b@example.com")
        #expect(files.isEmpty)
    }

    @Test func aDamagedFileGoesAway() throws {
        try keep("good")
        try Data("{".utf8).write(to: folder.appending(path: "bad.json"))
        #expect(texts(store()) == ["good"])
        #expect(files.count == 1)
    }

    @Test func oldTextsAndTooManyTextsGoAway() throws {
        try keep("old")
        time += UnansweredCommands.maxAge + 1
        #expect(texts(store()).isEmpty)
        #expect(files.isEmpty)
        for number in 0...UnansweredCommands.maxCount {
            time += 1
            try keep("\(number)")
        }
        #expect(files.count == UnansweredCommands.maxCount)
        #expect(texts(store()).first == "1")
    }

    @Test func aFolderThatCannotBeWrittenKeepsTheTextInMemory() async throws {
        try Data().write(to: folder)
        let store = store()
        let link = FakeChatLink()
        let model = await open(store, link: link)
        link.errors = [RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(link.commands.count == 1)
        #expect(model.unanswered.map(\.text) == ["a"])
    }

    enum End: CaseIterable { case removed, replaced, signedOut }

    /// Sign-out and the deletion of the account both call `deleteAll`.
    @Test(arguments: End.allCases, [false, true])
    func theTextsEndWithThePairing(_ end: End, _ isBroken: Bool) throws {
        let item = WeakItem()
        let unanswered = store()
        let saved = SavedComputers(
            item: item, account: "a@example.com", maker: .software,
            routes: ComputerRouteStore(defaults: .forOneTest()), unanswered: unanswered)
        try saved.save(World.studio)
        try keep()
        unanswered.open(World.studio)
        // A pairing that was not replaced keeps its texts.
        guard end != .replaced || !isBroken else { return }
        item.isBroken = isBroken
        switch end {
        case .removed: try? saved.delete(World.studio.id)
        case .replaced: try saved.save(SavedComputer(id: World.studio.id, name: "Studio", keys: Data([2])))
        case .signedOut: try? saved.deleteAll()
        }
        #expect(files.isEmpty)
        #expect(unanswered.waiting(for: World.studio, chatID: "chat").isEmpty)
        // A send that still runs keeps nothing.
        let message = ComputerChatText("late")
        let late = try ComputerChatEncoder(chatID: "chat").command(for: .send(message))
        unanswered.begin(late, message, for: World.studio, chatID: "chat")
        #expect(files.isEmpty)
    }

    // MARK: Chat

    @Test func theFileIsThereBeforeTheTextGoesAndEndsWithTheAnswer() async {
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        var count: Int?
        link.onCommand = { [unowned self] in count = files.count }
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(count == 1)
        #expect(files.isEmpty)
        #expect(model.unanswered.isEmpty)
        #expect(model.draft.isEmpty)
    }

    @Test func aTextThatDidNotGoIsNotKept() async {
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        link.errors = [RelayFailure.unreachable]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(files.isEmpty)
        #expect(model.draft == "a")
    }

    @Test func theSameDraftGoesAgainWithTheSameIdAndNotMoreThanTwoTimes() async throws {
        let first = FakeChatLink()
        var model = await open(store(), link: first)
        first.errors = [RelayFailure.answerLost, RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(!model.showsResultUnknown)
        await snapshot(model, first)
        await model.sendDraft(.send)
        #expect(first.asked.count == 1)

        // The count is the same after a restart, and nothing goes without the person.
        let second = FakeChatLink()
        model = await open(store(), link: second)
        await eventually("asked") { second.asked.count == 1 }
        #expect(second.commands.isEmpty)
        second.errors = [RelayFailure.answerLost]
        await model.sendAgain(try #require(model.unanswered.first))
        let commands = first.commands + second.commands
        #expect(commands.count == 3)
        #expect(Set(commands.map(\.id)).count == 1)
        #expect(try Set(commands.map(content)).count == 1)

        let third = FakeChatLink()
        model = await open(store(), link: third)
        let entry = try #require(model.unanswered.first)
        #expect(!model.canSendAgain(entry))
        await model.sendAgain(entry)
        model.draft = "a"
        #expect(!model.canSendDraft)
        await model.sendDraft(.send)
        #expect(third.commands.isEmpty)
        model.dismiss(entry)
        #expect(files.isEmpty)
        #expect(model.canSendDraft)
    }

    @Test func aChangedTextIsANewCommandAndTheOldOneStaysOnTheScreen() async {
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        link.errors = [RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        await snapshot(model, link)
        model.draft = "a b"
        await model.sendDraft(.send)
        #expect(link.commands.count == 2)
        #expect(Set(link.commands.map(\.id)).count == 2)
        #expect(model.unanswered.map(\.text) == ["a"])
    }

    @Test func aTextThatTheComputerDidIsNotSentAgain() async throws {
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        link.errors = [RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        await snapshot(model, link)
        link.ends = [.success(true)]
        await model.sendDraft(.send)
        #expect(link.commands.count == 1)
        #expect(model.draft.isEmpty)
        #expect(!model.isResultUnknown)
        #expect(files.isEmpty)
    }

    @Test func afterARestartTheComputerSaysWhatBecameOfTheText() async throws {
        try keep()
        var link = FakeChatLink()
        link.ends = [.success(true)]
        var model = await open(store(), link: link)
        await eventually("done") { model.unanswered.isEmpty }
        #expect(model.draft.isEmpty)
        #expect(files.isEmpty)

        try keep()
        link = FakeChatLink()
        let refusal = RelayFailure.refused(code: "failed", reason: "turn_running")
        link.ends = [.failure(refusal)]
        model = await open(store(), link: link)
        await eventually("refused") { model.unanswered.isEmpty }
        #expect(model.draft == "a")
        #expect(model.notice == .failed(refusal))
        #expect(link.commands.isEmpty)
        #expect(files.isEmpty)
    }

    @Test func aFailureOfTheSecondTryKeepsTheText() async throws {
        try keep()
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        link.errors = [RelayFailure.refused(code: "busy", reason: "")]
        await model.sendAgain(try #require(model.unanswered.first))
        #expect(link.commands.count == 1)
        #expect(model.unanswered.map(\.resends) == [1])
        #expect(files.count == 1)
    }

    @Test func aTextGoesAgainOnlyWithItsFiles() async throws {
        try keep(mediaIDs: ["f1"])
        let link = FakeChatLink()
        let draftFiles = FakeFiles()
        let model = await open(store(), link: link)
        model.panels.context.draftFiles = draftFiles
        let entry = try #require(model.unanswered.first)
        #expect(!model.canSendAgain(entry))
        await model.sendAgain(entry)
        #expect(link.commands.isEmpty)
        draftFiles.mediaIDs = ["f1"]
        #expect(model.canSendAgain(entry))
        await model.sendAgain(entry)
        #expect(link.commands.count == 1)
        #expect(files.isEmpty)
    }

    /// The person can pick a model that sees no images between the two tries.
    @Test func anImageForAModelThatSeesNoneDoesNotGoAgain() async throws {
        try keep(mediaIDs: ["f1"])
        let link = FakeChatLink()
        let draftFiles = FakeFiles()
        draftFiles.mediaIDs = ["f1"]
        draftFiles.isImageUnseen = true
        let model = await open(store(), link: link)
        model.panels.context.draftFiles = draftFiles
        let entry = try #require(model.unanswered.first)
        await model.sendAgain(entry)
        #expect(link.commands.isEmpty)
        #expect(model.notice == .noImages)
        #expect(model.unanswered.map(\.id) == [entry.id])
        #expect(draftFiles.mediaIDs == ["f1"])
        draftFiles.isImageUnseen = false
        await model.sendAgain(entry)
        #expect(link.commands.map(\.id) == [entry.id])
        #expect(files.isEmpty && draftFiles.mediaIDs.isEmpty)
    }

    @Test(arguments: [("unknown_file", ["f2"]), ("no_images", ["f1", "f2"])])
    func aRefusedFileOfTheSecondTryIsNamed(_ reason: String, _ left: [String]) async throws {
        try keep(mediaIDs: ["f1", "f2"])
        let link = FakeChatLink()
        let draftFiles = FakeFiles()
        draftFiles.mediaIDs = ["f1", "f2"]
        draftFiles.missing = ["f1"]
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        model.panels.context.draftFiles = draftFiles
        link.errors = [RelayFailure.refused(code: "failed", reason: reason)]
        await model.sendAgain(try #require(model.unanswered.first))
        #expect(link.commands.count == 1)
        #expect(model.notice == (reason == "no_images" ? .noImages : .filesMissing))
        #expect(draftFiles.mediaIDs == left)
    }

    enum Other: CaseIterable { case approval, refusal, stop }

    private func send(_ other: Other, _ model: ComputerChatModel<[String]>) async {
        switch other {
        case .approval: await model.approve(ComputerChatModelTests.approval)
        case .refusal: await model.deny(ComputerChatModelTests.approval)
        case .stop: await model.stop()
        }
    }

    @Test(arguments: Other.allCases, [false, true])
    func aLostResultStaysUnknownWhenTheLostTextEnds(_ other: Other, _ isDone: Bool) async throws {
        status.approvals = [ComputerChatModelTests.approval]
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        link.errors = [RelayFailure.answerLost, RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        #expect(!model.showsResultUnknown)
        await snapshot(model, link)
        await send(other, model)
        #expect(link.sent.count == 2)
        #expect(model.showsResultUnknown)
        await snapshot(model, link)
        if isDone {
            link.ends = [.success(true)]
            link.state.continuation.yield(.connected)
            await eventually("done") { model.unanswered.isEmpty }
        } else {
            model.dismiss(try #require(model.unanswered.first))
        }
        #expect(model.showsResultUnknown)
    }

    @Test func aResultThatGetsLostBeforeTheTextStaysUnknown() async throws {
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        let gate = Gate()
        link.sendGates = [gate]
        link.errors = [RelayFailure.answerLost, RelayFailure.answerLost]
        model.draft = "a"
        async let sent: Void = model.sendDraft(.send)
        await gate.isReached()
        await model.stop()
        #expect(model.showsResultUnknown)
        gate.open()
        await sent
        #expect(model.unanswered.map(\.text) == ["a"])
        #expect(model.showsResultUnknown)
        model.dismiss(try #require(model.unanswered.first))
        #expect(model.showsResultUnknown)
    }

    @Test(arguments: [
        ("yesterday it failed", "yesterday it failed\nyes"), ("yes", "yes"), ("yes ", "yes "), ("no\nyes", "no\nyes"),
    ])
    func aRefusedTextComesBackWhenTheDraftDoesNotHaveIt(_ draft: String, _ expected: String) async throws {
        try keep("yes")
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        model.draft = draft
        link.ends = [.failure(.refused(code: "failed", reason: "turn_running"))]
        link.state.continuation.yield(.connected)
        await eventually("refused") { model.unanswered.isEmpty }
        #expect(model.draft == expected)
    }

    /// The text goes out of the draft, but not what came back or what the person typed.
    @Test(
        arguments: [
            ("a\nlater", "later"), ("a \nlater", "later"), ("a", ""), ("later", "later"), ("a\nc", "a\nc"),
            ("a\nlater c", "a\nlater c"), ("a c\nlater", "a c\nlater"),
        ], [false, true])
    func aDoneTextLeavesTheDraftAfterATakeBack(_ drafts: (String, String), _ isSentAgain: Bool) async throws {
        status.queue = [ComputerChatModelTests.queued]
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        link.errors = [RelayFailure.answerLost]
        model.draft = "a"
        await model.sendDraft(.send)
        await snapshot(model, link)
        await model.takeBack(ComputerChatModelTests.queued)
        #expect(model.draft == "a\nlater")
        model.draft = drafts.0
        if isSentAgain {
            await model.sendAgain(try #require(model.unanswered.first))
            #expect(link.commands.count == 2)
        } else {
            link.ends = [.success(true)]
            link.state.continuation.yield(.connected)
            await eventually("done") { model.unanswered.isEmpty }
        }
        #expect(model.unanswered.isEmpty)
        #expect(model.draft == drafts.1)
    }

    private static let same = ComputerChatQueuedMessage(id: "m1", text: "a")

    /// The computer has the old command as done, but the person took its message back.
    @Test func aTakenBackTextStaysWhenItsOldCommandIsDone() async throws {
        let old = try keep()
        status.queue = [Self.same]
        let link = FakeChatLink()
        let gate = Gate()
        link.endGates = [gate]
        link.ends = [.success(true)]
        let model = await open(store(), link: link)
        await gate.isReached()
        await model.takeBack(Self.same)
        gate.open()
        await eventually("done") { model.unanswered.isEmpty }
        #expect(model.draft == "a")
        #expect(link.commands.isEmpty)
        await model.sendDraft(.send)
        #expect(link.commands.count == 1)
        #expect(link.commands.first?.id != old.id)
        #expect(model.draft.isEmpty)
    }

    /// The first tap sends the text, also when the old command cannot go again.
    @Test(arguments: [false, true])
    func aTakenBackTextGoesWithANewId(_ isLost: Bool) async throws {
        let old = try keep()
        let saved = store()
        saved.open(World.studio)
        for _ in 0..<UnansweredCommands.maxResends {
            saved.begin(old, ComputerChatText("a"), for: World.studio, chatID: "chat")
            saved.end(old.id)
        }
        status.queue = [Self.same]
        let link = FakeChatLink()
        let model = await open(saved, link: link)
        await eventually("asked") { link.asked.count == 1 }
        await model.takeBack(Self.same)
        if isLost { link.errors = [RelayFailure.answerLost] }
        await model.sendDraft(.send)
        let new = try #require(link.commands.first)
        #expect(new.id != old.id)
        #expect(model.unanswered.map(\.id) == (isLost ? [old.id, new.id] : [old.id]))
        #expect(model.draft == (isLost ? "a" : ""))
        guard isLost else { return }
        // The draft is the new text now, so it keeps the new id.
        await snapshot(model, link)
        await model.sendDraft(.send)
        #expect(link.commands.map(\.id) == [new.id, new.id])
        #expect(model.unanswered.map(\.id) == [old.id])
        #expect(model.draft.isEmpty)
    }

    @Test func aTakenBackTextStaysAfterASendThatFailed() async throws {
        try keep()
        status.queue = [Self.same]
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        await model.takeBack(Self.same)
        link.errors = [RelayFailure.unreachable]
        await model.sendDraft(.send)
        #expect(model.unanswered.count == 1)
        link.ends = [.success(true)]
        link.state.continuation.yield(.connected)
        await eventually("done") { model.unanswered.isEmpty }
        #expect(model.draft == "a")
    }

    enum Outcome: CaseIterable { case done, refused, sentAgain }

    /// The draft has the sent text, equal texts that came back, or both.
    @Test(
        arguments: [
            // Is the sent text in the draft, the number of take-backs, the draft after an edit, and its end.
            (true, 1, "a\na", "a"), (true, 1, "a", "a"), (true, 1, "a\nb", "a\nb"), (true, 2, "a\na\na", "a\na"),
            (false, 1, "a", "a"), (false, 1, "a ", "a "), (false, 2, "a\na", "a\na"), (false, 2, "a", "a"),
        ], Outcome.allCases)
    func equalTextsThatCameBackStay(_ row: (Bool, Int, String, String), _ outcome: Outcome) async throws {
        let (isWritten, count, edited, end) = row
        status.queue = [Self.same]
        if !isWritten { try keep() }
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        if isWritten {
            link.errors = [RelayFailure.answerLost]
            model.draft = "a"
            await model.sendDraft(.send)
            await snapshot(model, link)
        } else {
            await eventually("asked") { link.asked.count == 1 }
        }
        for _ in 0..<count { await model.takeBack(Self.same) }
        model.draft = edited
        let entry = try #require(model.unanswered.first)
        switch outcome {
        case .done, .refused:
            let refusal = RelayFailure.refused(code: "failed", reason: "turn_running")
            link.ends = [outcome == .done ? .success(true) : .failure(refusal)]
            link.state.continuation.yield(.connected)
            await eventually("ended") { model.unanswered.isEmpty }
        case .sentAgain:
            await model.sendAgain(entry)
            #expect(link.commands.last?.id == entry.id)
        }
        #expect(model.unanswered.isEmpty)
        #expect(model.draft == (outcome == .refused ? edited : end))
    }

    @Test(arguments: [false, true])
    func aMessageWithOnlyFilesEndsAfterATakeBack(_ isRefused: Bool) async throws {
        try keep("", mediaIDs: ["f1"])
        status.queue = [ComputerChatModelTests.queued]
        let link = FakeChatLink()
        let draftFiles = FakeFiles()
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        model.panels.context.draftFiles = draftFiles
        draftFiles.mediaIDs = ["f1"]
        await model.takeBack(ComputerChatModelTests.queued)
        link.ends = [isRefused ? .failure(.refused(code: "failed", reason: "turn_running")) : .success(true)]
        link.state.continuation.yield(.connected)
        await eventually("ended") { model.unanswered.isEmpty }
        #expect(model.draft == "later")
        #expect(draftFiles.mediaIDs == (isRefused ? ["f1"] : []))
    }

    // MARK: The end of an old text during a send

    /// The old text "a" waits, and the draft is "a" and the message that came back after it.
    private func openWithATakeBack(_ link: FakeChatLink) async throws -> ComputerChatModel<[String]> {
        try keep()
        status.queue = [ComputerChatModelTests.queued]
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 1 }
        model.draft = "a"
        await model.takeBack(ComputerChatModelTests.queued)
        #expect(model.draft == "a\nlater")
        // The take-back opened the key, so the send would not ask.
        world.unlock.lock()
        return model
    }

    /// Runs `send`, and `change` during Face ID or before the answer of the computer.
    private func during(
        faceID: Bool, _ link: FakeChatLink, _ send: @escaping @MainActor () async -> Void, _ change: () async -> Void
    ) async {
        let gate = Gate()
        if faceID { world.key.gates[World.studio.id] = gate } else { link.sendGates = [gate] }
        let running = Task { await send() }
        await gate.isReached()
        await change()
        gate.open()
        await running.value
        world.key.gates = [:]
    }

    /// The computer says now what became of the old text.
    private func endOldText(_ link: FakeChatLink, _ end: Result<Bool, RelayFailure> = .success(true)) async {
        link.ends = [end]
        link.state.continuation.yield(.connected)
        await eventually("asked") { link.ends.isEmpty }
        for _ in 0..<10 { await Task.yield() }
    }

    @Test func anOldTextThatEndsDuringFaceIDStopsTheSend() async throws {
        let link = FakeChatLink()
        let model = try await openWithATakeBack(link)
        await during(faceID: true, link, { await model.sendDraft(.send) }) { await endOldText(link) }
        #expect(link.commands.isEmpty)
        #expect(model.notice == .chatChanged)
        #expect(model.unanswered.isEmpty)
        #expect(model.draft == "later")
        await model.sendDraft(.send)
        #expect(link.commands.count == 1)
        #expect(link.sent.last == .send(ComputerChatText("later")))
        #expect(model.draft.isEmpty)
    }

    @Test(arguments: [
        (RelayFailure?.none, "", []), (.unreachable, "later", []), (.answerLost, "a\nlater", ["a\nlater"]),
    ])
    func anOldTextThatEndsBeforeTheAnswerWaitsForIt(_ row: (RelayFailure?, String, [String])) async throws {
        let (failure, draft, unanswered) = row
        let link = FakeChatLink()
        let model = try await openWithATakeBack(link)
        if let failure { link.errors = [failure] }
        await during(faceID: false, link, { await model.sendDraft(.send) }) {
            await endOldText(link)
            #expect(model.draft == "a\nlater")
        }
        #expect(link.commands.count == 1)
        #expect(model.draft == draft)
        #expect(model.unanswered.map(\.text) == unanswered)
    }

    /// Two texts are equal, and the draft is one of them.
    @Test func anEqualTextThatEndsDuringFaceIDStopsTheSecondTry() async throws {
        try keep()
        time += 1
        let last = try keep()
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        await eventually("asked") { link.asked.count == 2 }
        model.draft = "a"
        await during(faceID: true, link, { await model.sendDraft(.send) }) { await endOldText(link) }
        #expect(link.commands.isEmpty)
        #expect(model.notice == .chatChanged)
        #expect(model.draft.isEmpty)
        #expect(model.unanswered.map(\.id) == [last.id])
    }

    /// A refused text did not run, so it does not stop the send. It comes back if the send did not have it.
    @Test(arguments: [("a\nlater", ""), ("c", "a")], [false, true])
    func anOldTextThatIsRefusedDuringASend(_ drafts: (String, String), _ faceID: Bool) async throws {
        let link = FakeChatLink()
        let model = try await openWithATakeBack(link)
        model.draft = drafts.0
        await during(faceID: faceID, link, { await model.sendDraft(.send) }) {
            await endOldText(link, .failure(.refused(code: "failed", reason: "turn_running")))
            #expect(model.draft == drafts.0)
        }
        #expect(link.commands.count == 1)
        #expect(model.unanswered.isEmpty)
        #expect(model.draft == drafts.1)
    }

    @Test func aDismissalDuringASendDoesNotKeepADoneTextInTheDraft() async throws {
        let link = FakeChatLink()
        let model = try await openWithATakeBack(link)
        link.errors = [RelayFailure.unreachable]
        let entry = try #require(model.unanswered.first)
        await during(faceID: false, link, { await model.sendDraft(.send) }) {
            await endOldText(link)
            model.dismiss(entry)
        }
        #expect(model.unanswered.isEmpty)
        #expect(model.draft == "later")
    }

    @Test func aChatThatClosesDuringASendStaysEmpty() async throws {
        let link = FakeChatLink()
        let model = try await openWithATakeBack(link)
        link.errors = [RelayFailure.unreachable]
        await during(faceID: false, link, { await model.sendDraft(.send) }) {
            await endOldText(link, .failure(.refused(code: "failed", reason: "turn_running")))
            model.close()
        }
        #expect(model.draft.isEmpty)
        // The next visit asks again.
        #expect(Set(texts(store())) == ["a", "a\nlater"])
    }

    @Test(arguments: [RelayFailure.unreachable, .refused(code: "busy", reason: "")])
    func aTextThatFailsAfterThePersonLeftTheChatIsKept(_ failure: RelayFailure) async throws {
        let first = FakeChatLink()
        var model = await open(store(), link: first)
        let gate = Gate()
        first.sendGates = [gate]
        first.errors = [failure]
        model.draft = "a"
        let left = model
        async let sent: Void = left.sendDraft(.send)
        await gate.isReached()
        left.close()
        gate.open()
        await sent

        let second = FakeChatLink()
        model = await open(store(), link: second)
        await eventually("asked") { second.asked.count == 1 }
        #expect(second.commands.isEmpty)
        await model.sendAgain(try #require(model.unanswered.first))
        #expect(second.commands.map(\.id) == first.commands.map(\.id))
        #expect(files.isEmpty)
    }

    @Test func aRemovedPairingDeletesItsTexts() async throws {
        try keep()
        let link = FakeChatLink()
        let model = await open(store(), link: link)
        #expect(model.unanswered.count == 1)
        link.state.continuation.yield(.stopped(.removed))
        await eventually("deleted") { model.unanswered.isEmpty }
        #expect(files.isEmpty)
    }
}
