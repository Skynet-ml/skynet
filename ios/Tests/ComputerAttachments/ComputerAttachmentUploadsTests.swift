import Foundation
import Testing

@testable import Skynet

/// Acts as the computer: it checks each command as the real handler does.
private actor FakeComputer: ComputerAttachmentSending {
    enum Step: Equatable { case begin, part(Int), end, cancel }
    enum Fault: Equatable {
        /// The command does not arrive.
        case lost
        /// The command runs, but its answer does not arrive.
        case answerLost
        /// The command does not arrive, but the connection stays.
        case noAnswer
        case refused(String)
        case locked
    }

    private(set) var steps: [Step] = []
    private(set) var offers: [ComputerAttachmentOffer] = []
    private(set) var files: [Data] = []
    private var open: (id: String, offer: ComputerAttachmentOffer, parts: [Data])?
    private var ended: [String: String] = [:]
    private var faults: [(step: Step, fault: Fault)] = []
    private var held: Step?
    private var hold: CheckedContinuation<Void, Never>?
    private var reached: CheckedContinuation<Void, Never>?

    var hasOpenTransfer: Bool { open != nil }

    func fail(_ step: Step, _ fault: Fault) { faults.append((step, fault)) }
    func forgetTransfer() { open = nil }
    func modelSeesNoImages() -> Bool { false }

    /// Stops the computer at this step until `release()`.
    func hold(at step: Step) { held = step }
    func waitUntilHeld() async {
        if hold == nil { await withCheckedContinuation { reached = $0 } }
    }
    func release() {
        hold?.resume()
        hold = nil
    }

    func begin(_ offer: ComputerAttachmentOffer) async throws -> ComputerAttachmentTransfer {
        try await run(.begin) {
            offers.append(offer)
            if let open {
                guard open.offer == offer else { throw ComputerAttachmentError.refused("busy") }
            } else {
                open = (UUID().uuidString, offer, [])
            }
            return ComputerAttachmentTransfer(id: open!.id, nextPart: open!.parts.count)
        }
    }

    func part(_ transferID: String, index: Int, data: Data) async throws {
        try await run(.part(index)) {
            guard open?.id == transferID else { throw ComputerAttachmentError.refused("not_found") }
            guard index == open!.parts.count else { throw ComputerAttachmentError.refused("wrong_part") }
            open!.parts.append(data)
        }
    }

    func end(_ transferID: String) async throws -> String {
        try await run(.end) {
            if let mediaID = ended[transferID] { return mediaID }
            guard let transfer = open, transfer.id == transferID else {
                throw ComputerAttachmentError.refused("not_found")
            }
            open = nil
            files.append(transfer.parts.reduce(Data(), +))
            ended[transferID] = "media-\(files.count)"
            return ended[transferID]!
        }
    }

    func cancel(_ transferID: String) async throws {
        try await run(.cancel) {
            if open?.id == transferID { open = nil }
        }
    }

    private func run<Answer>(_ step: Step, _ work: () throws -> Answer) async throws -> Answer {
        steps.append(step)
        if held == step {
            held = nil
            await withCheckedContinuation {
                hold = $0
                reached?.resume()
                reached = nil
            }
        }
        guard let index = faults.firstIndex(where: { $0.step == step }) else { return try work() }
        switch faults.remove(at: index).fault {
        case .lost: throw ComputerAttachmentError.connectionLost
        case .noAnswer: throw ComputerAttachmentError.answerLost
        case .refused(let code): throw ComputerAttachmentError.refused(code)
        case .locked: throw ComputerAttachmentError.locked(.cancelled)
        case .answerLost:
            _ = try work()
            throw ComputerAttachmentError.connectionLost
        }
    }
}

/// Writes a JPEG name and new bytes, so a test can see that the picked bytes never leave the phone.
private struct FakePhotos: ComputerPhotoPreparing {
    static let result = Data("jpeg with no location".utf8)
    var fails = false
    var bytes = Self.result

    func prepare(_ file: ComputerAttachmentFile, maxBytes: Int) async throws -> ComputerAttachmentFile {
        #expect(maxBytes == 3 * 1024 * 1024)
        if fails { throw CocoaError(.fileReadCorruptFile) }
        let name = (file.name as NSString).deletingPathExtension + ".jpg"
        return try makeFile(name, bytes, type: "image/jpeg")
    }
}

private func makeFile(_ name: String, _ data: Data, type: String = "text/plain") throws -> ComputerAttachmentFile {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try data.write(to: url)
    return ComputerAttachmentFile(url: url, name: name, type: type)
}

private func bytes(_ count: Int) -> Data {
    Data((0..<count).map { UInt8(truncatingIfNeeded: $0 &* 31 &+ $0 / 251) })
}

/// Four parts: three full ones and a short one.
private let fourParts = bytes(3 * 128 * 1024 + 7)

@MainActor
private func wait(
    _ sourceLocation: SourceLocation = #_sourceLocation, until condition: () async -> Bool
) async throws {
    for _ in 0..<2000 {
        if await condition() { return }
        try await Task.sleep(for: .milliseconds(2))
    }
    Issue.record("The state did not come.", sourceLocation: sourceLocation)
}

@MainActor
@Suite struct ComputerAttachmentUploadsTests {
    private let computer = FakeComputer()

    private func uploads(photos: FakePhotos = FakePhotos()) -> ComputerAttachmentUploads {
        ComputerAttachmentUploads(sender: computer, photos: photos, retryPause: .milliseconds(20))
    }

    @Test func sendsAFileInPartsWithItsHash() async throws {
        let uploads = uploads()
        let file = try makeFile("notes.txt", Data("abc".utf8))
        let large = try makeFile("build.log", fourParts)
        uploads.add([file, large])
        #expect(!uploads.isReady)
        try await wait { uploads.isReady }

        #expect(uploads.mediaIDs == ["media-1", "media-2"])
        #expect(uploads.items.map(\.progress) == [1, 1])
        #expect(await computer.files == [Data("abc".utf8), fourParts])
        let offers = await computer.offers
        #expect(offers[0].sha256 == "ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0")
        #expect(offers.map(\.size) == [3, fourParts.count])
        #expect(await computer.steps == [
            .begin, .part(0), .end, .begin, .part(0), .part(1), .part(2), .part(3), .end,
        ])
        #expect(!FileManager.default.fileExists(atPath: file.url.path))
    }

    @Test func anEmptyDraftIsReadyAndAnEmptyFileArrives() async throws {
        let uploads = uploads()
        #expect(uploads.isReady)
        uploads.add([try makeFile("empty.txt", Data())])
        try await wait { uploads.isReady }
        #expect(await computer.steps == [.begin, .end])
    }

    @Test func showsTheProgressOfTheParts() async throws {
        let uploads = uploads()
        await computer.hold(at: .part(2))
        uploads.add([try makeFile("build.log", fourParts)])
        await computer.waitUntilHeld()
        #expect(uploads.items[0].phase == .sending)
        #expect(uploads.items[0].progress == Double(2 * 128 * 1024) / Double(fourParts.count))
        await computer.release()
        try await wait { uploads.isReady }
    }

    @Test func cancelStopsTheTransferAndTheNextFileGoes() async throws {
        let uploads = uploads()
        await computer.hold(at: .part(1))
        let first = try makeFile("build.log", fourParts)
        uploads.add([first, try makeFile("notes.txt", Data("abc".utf8))])
        await computer.waitUntilHeld()
        uploads.remove(uploads.items[0].id)
        #expect(uploads.items.map(\.name) == ["notes.txt"])
        await computer.release()
        try await wait { uploads.isReady }

        #expect(await computer.files == [Data("abc".utf8)])
        #expect(await computer.steps == [.begin, .part(0), .part(1), .cancel, .begin, .part(0), .end])
        #expect(!FileManager.default.fileExists(atPath: first.url.path))
    }

    @Test func onlyTheFilesThatWentLeaveTheDraft() async throws {
        let uploads = uploads()
        uploads.add([try makeFile("first.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        let sent = uploads.mediaIDs
        uploads.add([try makeFile("second.txt", Data("def".utf8))])
        uploads.remove(mediaIDs: sent)
        #expect(uploads.items.map(\.name) == ["second.txt"])
        try await wait { uploads.isReady }
        #expect(uploads.mediaIDs.count == 1 && uploads.mediaIDs != sent)
    }

    @Test func cancelDuringTheBeginLeavesNoOpenTransfer() async throws {
        let uploads = uploads()
        await computer.hold(at: .begin)
        uploads.add([try makeFile("build.log", fourParts)])
        await computer.waitUntilHeld()
        uploads.removeAll()
        await computer.release()
        try await wait { await computer.steps == [.begin, .cancel] }
        #expect(await !computer.hasOpenTransfer)
    }

    @Test func aFailureKeepsTheDraftAndTryAgainSendsIt() async throws {
        let uploads = uploads()
        await computer.fail(.end, .refused("wrong_hash"))
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.mediaIDs.count == 1 }
        #expect(uploads.items.map(\.name) == ["build.log", "notes.txt"])
        #expect(uploads.items[0].phase == .failed(.notSent))
        #expect(!uploads.isReady)

        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data("abc".utf8), fourParts])
        #expect(uploads.mediaIDs == ["media-2", "media-1"])
    }

    @Test(arguments: [FakeComputer.Fault.lost, .answerLost])
    fileprivate func aNetworkChangeContinuesFromTheLastPart(fault: FakeComputer.Fault) async throws {
        let uploads = uploads()
        await computer.fail(.part(2), fault)
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        #expect(uploads.items[0].progress > 0.5)
        #expect(uploads.items[1].phase == .waitingForConnection)
        #expect(await computer.steps == [.begin, .part(0), .part(1), .part(2)])

        uploads.connectionReturned(isUnlocked: true)
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts, Data("abc".utf8)])
        let next: [FakeComputer.Step] = fault == .lost ? [.begin, .part(2), .part(3)] : [.begin, .part(3)]
        #expect(await Array(computer.steps.dropFirst(4).prefix(next.count)) == next)
    }

    /// Nothing says that the connection is back, because it never went away.
    @Test(arguments: [FakeComputer.Step.begin, .part(2), .end])
    fileprivate func aLostAnswerWithAConnectionTriesAgainByItself(step: FakeComputer.Step) async throws {
        let uploads = uploads()
        for _ in 0..<3 { await computer.fail(step, .noAnswer) }
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts, Data("abc".utf8)])
        #expect(await computer.steps.filter { $0 == .part(0) }.count == 2)
    }

    @Test func aProgressBetweenLostAnswersStartsTheCountAgain() async throws {
        let uploads = uploads()
        for part in 0..<4 {
            for _ in 0..<2 { await computer.fail(.part(part), .noAnswer) }
        }
        uploads.add([try makeFile("build.log", fourParts)])
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts])
    }

    @Test func aComputerThatNeverAnswersStopsAndOffersAnotherTry() async throws {
        let uploads = uploads()
        for _ in 0..<4 { await computer.fail(.part(2), .noAnswer) }
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .noAnswer }
        #expect(uploads.items[1].phase == .noAnswer && !uploads.isReady)
        #expect(await computer.steps.filter { $0 == .part(2) }.count == 4)

        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts, Data("abc".utf8)])
    }

    @Test(arguments: [true, false])
    func aReconnectAlsoContinuesAfterNoAnswer(isUnlocked: Bool) async throws {
        let uploads = uploads()
        for _ in 0..<4 { await computer.fail(.part(0), .noAnswer) }
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .noAnswer }
        uploads.connectionReturned(isUnlocked: isUnlocked)
        if !isUnlocked {
            #expect(uploads.items[0].phase == .locked(.cancelled))
            uploads.tryAgain(uploads.items[0].id)
        }
        try await wait { uploads.isReady }
    }

    @Test func aFileRemovedBetweenTheTriesIsCancelled() async throws {
        let uploads = uploads()
        await computer.hold(at: .part(1))
        await computer.fail(.part(1), .noAnswer)
        await computer.fail(.cancel, .noAnswer)
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        await computer.waitUntilHeld()
        uploads.remove(uploads.items[0].id)
        await computer.release()
        try await wait { uploads.isReady }
        #expect(await computer.steps == [.begin, .part(0), .part(1), .cancel, .cancel, .begin, .part(0), .end])
        #expect(await computer.files == [Data("abc".utf8)])
    }

    @Test func aClosedKeyKeepsTheFilesAndUnlockContinues() async throws {
        let uploads = uploads()
        await computer.fail(.part(2), .locked)
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .locked(.cancelled) }
        #expect(uploads.items[1].phase == .locked(.cancelled) && !uploads.isReady)
        // A reconnect does not ask for Face ID again.
        uploads.connectionReturned(isUnlocked: true)
        #expect(uploads.items[0].phase == .locked(.cancelled))

        uploads.tryAgain(uploads.items[1].id)
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts, Data("abc".utf8)])
        #expect(await Array(computer.steps.prefix(6)) == [.begin, .part(0), .part(1), .part(2), .begin, .part(2)])
    }

    @Test func aReconnectWithAClosedKeyWaitsForThePerson() async throws {
        let uploads = uploads()
        await computer.fail(.part(0), .lost)
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        uploads.connectionReturned(isUnlocked: false)
        #expect(uploads.items[0].phase == .locked(.cancelled))
        #expect(await computer.steps == [.begin, .part(0)])
        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
    }

    @Test func aLostAnswerToTheEndStoresOneFile() async throws {
        let uploads = uploads()
        await computer.fail(.end, .answerLost)
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
        #expect(await computer.files.count == 1)
        #expect(await computer.steps == [.begin, .part(0), .end, .end])
    }

    @Test func aTransferThatTheComputerDroppedStartsAgain() async throws {
        let uploads = uploads()
        await computer.fail(.part(2), .lost)
        uploads.add([try makeFile("build.log", fourParts)])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        await computer.forgetTransfer()
        uploads.connectionReturned(isUnlocked: true)
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts])
    }

    @Test func aFileRemovedWhileOfflineIsCancelledFirst() async throws {
        let uploads = uploads()
        await computer.fail(.part(1), .lost)
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        uploads.remove(uploads.items[0].id)
        uploads.connectionReturned(isUnlocked: true)
        try await wait { uploads.isReady }
        #expect(await computer.steps.suffix(4) == [.cancel, .begin, .part(0), .end])
        #expect(await computer.files == [Data("abc".utf8)])
    }

    @Test func aLostAnswerToTheCancelLetsTheNextFileTryAgain() async throws {
        let uploads = uploads()
        await computer.hold(at: .part(1))
        await computer.fail(.cancel, .answerLost)
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        await computer.waitUntilHeld()
        uploads.remove(uploads.items[0].id)
        await computer.release()
        try await wait { uploads.items[0].phase == .waitingForConnection }

        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data("abc".utf8)])
    }

    @Test func aFileAddedAfterALostCancelGoesWithNoFurtherAction() async throws {
        let uploads = uploads()
        await computer.hold(at: .part(1))
        await computer.fail(.cancel, .lost)
        uploads.add([try makeFile("build.log", fourParts)])
        await computer.waitUntilHeld()
        uploads.removeAll()
        await computer.release()
        try await wait { await computer.steps.last == .cancel }
        // The phone must see the lost answer before the person adds a file.
        try await Task.sleep(for: .milliseconds(50))

        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data("abc".utf8)])
    }

    /// Each command loses its answer, or does not arrive, before or after the person removes the file.
    @Test(arguments: [FakeComputer.Step.begin, .part(1), .end], [FakeComputer.Fault.lost, .answerLost])
    fileprivate func aRemovedFileNeverBlocksTheNextOne(step: FakeComputer.Step, fault: FakeComputer.Fault) async throws {
        for removesDuringTheCommand in [true, false] {
            let computer = FakeComputer()
            let uploads = ComputerAttachmentUploads(sender: computer, photos: FakePhotos())
            await computer.fail(step, fault)
            if removesDuringTheCommand { await computer.hold(at: step) }
            uploads.add([try makeFile("build.log", fourParts)])
            if removesDuringTheCommand {
                await computer.waitUntilHeld()
                uploads.removeAll()
                await computer.release()
            } else {
                try await wait { uploads.items[0].phase == .waitingForConnection }
                uploads.removeAll()
            }
            uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
            try await wait {
                // The lost command can come after the new file, which then offers "Try again".
                if uploads.items[0].phase == .waitingForConnection { uploads.tryAgain(uploads.items[0].id) }
                return uploads.isReady
            }
            #expect(await computer.files.last == Data("abc".utf8))
            #expect(await !computer.hasOpenTransfer)
        }
    }

    @Test func anOpenTransferGoesBeforeAFileThatThePersonTriesAgain() async throws {
        let uploads = uploads()
        await computer.fail(.begin, .refused("storage_full"))
        await computer.fail(.part(2), .lost)
        uploads.add([try makeFile("notes.txt", Data("abc".utf8)), try makeFile("build.log", fourParts)])
        try await wait { uploads.items[1].phase == .waitingForConnection }
        #expect(uploads.items[0].phase == .failed(.storageFull))

        uploads.tryAgain(uploads.items[0].id)
        try await wait { uploads.isReady }
        #expect(await computer.files == [fourParts, Data("abc".utf8)])
    }

    @Test func aFileThatFailsAfterALostBeginLeavesNoOpenTransfer() async throws {
        let uploads = uploads()
        await computer.fail(.begin, .answerLost)
        let file = try makeFile("build.log", fourParts)
        uploads.add([file, try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .waitingForConnection }
        try FileManager.default.removeItem(at: file.url)
        uploads.connectionReturned(isUnlocked: true)
        try await wait { uploads.mediaIDs.count == 1 }
        #expect(uploads.items[0].phase == .failed(.unreadable))
        #expect(await computer.files == [Data("abc".utf8)])
    }

    @Test func aMessageTakesTenFiles() async throws {
        let uploads = uploads()
        let files = try (0..<11).map { try makeFile("\($0).txt", Data("\($0)".utf8)) }
        uploads.add(files)
        #expect(uploads.items.count == 10)
        #expect(uploads.hasTooManyFiles)
        #expect(!FileManager.default.fileExists(atPath: files[10].url.path))
        try await wait { uploads.isReady }
        uploads.remove(uploads.items[0].id)
        #expect(!uploads.hasTooManyFiles)
        uploads.add([try makeFile("last.txt", Data("last".utf8))])
        #expect(uploads.items.count == 10)
        #expect(!uploads.hasTooManyFiles)
    }

    @Test func theFilesOfATakenBackMessageAreReadyAtOnce() async throws {
        let uploads = uploads()
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        let steps = await computer.steps
        #expect(uploads.hasRoom(for: 9) && !uploads.hasRoom(for: 10))
        uploads.add(mediaIDs: ["m1", "m2"], names: ["a.png", "b.txt"])
        #expect(uploads.isReady && !uploads.hasTooManyFiles)
        #expect(uploads.items.map(\.name) == ["notes.txt", "a.png", "b.txt"])
        #expect(uploads.mediaIDs == ["media-1", "m1", "m2"])
        uploads.remove(mediaIDs: ["m1"])
        #expect(uploads.mediaIDs == ["media-1", "m2"])
        #expect(await computer.steps == steps)
    }

    /// The computer says only that one file is missing. It deletes a file that no message used for a day.
    @Test func onlyTheOldFilesLeaveTheDraftWhenOneIsMissing() async throws {
        var time = ContinuousClock.now
        let uploads = ComputerAttachmentUploads(sender: computer, photos: FakePhotos(), now: { time })
        uploads.add([try makeFile("old.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        time = time.advanced(by: .seconds(24 * 60 * 60))
        uploads.add([try makeFile("new.txt", Data("def".utf8)), try makeFile("last.txt", Data("ghi".utf8))])
        try await wait { uploads.isReady }
        uploads.add(mediaIDs: ["m1"], names: ["back.txt"])

        uploads.removeMissing(mediaIDs: ["media-1", "media-2", "m1"])
        // The computer renewed the age of the file that came back.
        #expect(uploads.items.map(\.name) == ["new.txt", "last.txt", "back.txt"])
        // No file is old, so the phone does not know which one is missing.
        uploads.removeMissing(mediaIDs: ["media-2"])
        #expect(uploads.items.map(\.name) == ["last.txt", "back.txt"])
    }

    @Test func aFileOverTwentyMegabytesNeverLeavesThePhone() async throws {
        let uploads = uploads()
        uploads.add([try makeFile("disk.img", Data(count: 20 * 1024 * 1024 + 1))])
        try await wait { uploads.items[0].phase == .failed(.tooLarge) }
        #expect(await computer.steps.isEmpty)
        uploads.tryAgain(uploads.items[0].id)
        #expect(uploads.items[0].phase == .failed(.tooLarge))
    }

    @Test func aPhotoGoesOnlyAfterItsLocationIsRemoved() async throws {
        let uploads = uploads()
        let picked = try makeFile("IMG_1.HEIC", Data("GPS 32.08 34.78".utf8), type: "image/heic")
        uploads.add([picked])
        try await wait { uploads.isReady }
        #expect(await computer.files == [FakePhotos.result])
        #expect(await computer.offers.map(\.name) == ["IMG_1.jpg"])
        #expect(await computer.offers.map(\.type) == ["image/jpeg"])
        #expect(!FileManager.default.fileExists(atPath: picked.url.path))
    }

    @Test func aPhotoThatCannotBePreparedIsNotSent() async throws {
        let uploads = uploads(photos: FakePhotos(fails: true))
        uploads.add([try makeFile("IMG_1.HEIC", Data("GPS".utf8), type: "image/heic")])
        try await wait { uploads.items[0].phase == .failed(.unreadable) }
        #expect(await computer.steps.isEmpty)
    }

    /// The name says nothing, or something else, but the computer finds an image in the content.
    @Test(arguments: [
        Data([0x89]) + Data("PNG\r\n\u{1A}\n".utf8), Data([0xFF, 0xD8, 0xFF, 0xE1]), Data("GIF87a".utf8),
        Data("GIF89a".utf8), Data("RIFF....WEBP".utf8), Data("....ftypheic".utf8), Data("....ftypavif".utf8),
    ])
    func anImageWithAnotherTypeIsNeverSentAsItIs(start: Data) async throws {
        for type in ["application/octet-stream", "text/plain", "image/svg+xml"] {
            let uploads = uploads(photos: FakePhotos(fails: true))
            uploads.add([try makeFile("IMG_0001", start + Data("GPS 32.08 34.78".utf8), type: type)])
            try await wait { uploads.items[0].phase == .failed(.unreadable) }
        }
        #expect(await computer.steps.isEmpty)
    }

    @Test(arguments: ["RIFF....WAVEfmt ", "....ftypisom", "%PDF-1.4", "#define a_width 8"])
    func anotherFileGoesAsItIs(content: String) async throws {
        let uploads = uploads(photos: FakePhotos(fails: true))
        uploads.add([try makeFile("file", Data(content.utf8), type: "application/octet-stream")])
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data(content.utf8)])
    }

    /// A photo from the cloud can finish its load after the person left the chat.
    @Test func aClosedDraftTakesNoFileAndDeletesTheCopy() async throws {
        let uploads = uploads()
        uploads.close()
        let photo = try makeFile("IMG_1.HEIC", Data("GPS".utf8), type: "image/heic")
        uploads.add([photo])
        #expect(uploads.items.isEmpty)
        #expect(!FileManager.default.fileExists(atPath: photo.url.path))
        #expect(await computer.steps.isEmpty)
    }

    /// The system stopped the app during a transfer, so the computer still has one that the phone forgot.
    @Test func aBusyComputerGetsTheFileALittleLater() async throws {
        let uploads = uploads()
        for _ in 0..<3 { await computer.fail(.begin, .refused("busy")) }
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.isReady }
        #expect(await computer.steps == [.begin, .begin, .begin, .begin, .part(0), .end])
    }

    @Test func aComputerThatStaysBusyEndsTheWait() async throws {
        let uploads = uploads()
        for _ in 0..<50 { await computer.fail(.begin, .refused("busy")) }
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .failed(.notSent) }
        #expect(await computer.steps.count == 12)
    }

    @Test func aFileRemovedDuringTheWaitDoesNotGo() async throws {
        let uploads = uploads()
        await computer.hold(at: .begin)
        await computer.fail(.begin, .refused("busy"))
        uploads.add([try makeFile("build.log", fourParts), try makeFile("notes.txt", Data("abc".utf8))])
        await computer.waitUntilHeld()
        uploads.remove(uploads.items[0].id)
        await computer.release()
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data("abc".utf8)])
        #expect(await computer.steps == [.begin, .begin, .part(0), .end])
    }

    @Test func anSVGGoesAsItIs() async throws {
        let uploads = uploads(photos: FakePhotos(fails: true))
        uploads.add([try makeFile("logo.svg", Data("<svg/>".utf8), type: "image/svg+xml")])
        try await wait { uploads.isReady }
        #expect(await computer.files == [Data("<svg/>".utf8)])
    }

    @Test func aPreparedPhotoOverTheImageLimitIsNotSent() async throws {
        let uploads = uploads(photos: FakePhotos(bytes: Data(count: 3 * 1024 * 1024 + 1)))
        uploads.add([try makeFile("IMG_1.HEIC", Data("x".utf8), type: "image/heic")])
        try await wait { uploads.items[0].phase == .failed(.tooLarge) }
        #expect(await computer.steps.isEmpty)
    }

    @Test(arguments: [
        ("too_large", ComputerAttachmentUploads.Failure.tooLarge),
        ("unsupported_type", .unsupportedType),
        ("storage_full", .storageFull),
        ("disk_full", .diskFull),
        ("rate_limited", .tooManyUploads),
        ("not_saved", .notSent),
    ])
    func aRefusalSaysWhy(code: String, failure: ComputerAttachmentUploads.Failure) async throws {
        let uploads = uploads()
        await computer.fail(.begin, .refused(code))
        uploads.add([try makeFile("notes.txt", Data("abc".utf8))])
        try await wait { uploads.items[0].phase == .failed(failure) }
    }
}
