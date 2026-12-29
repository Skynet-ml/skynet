import CoreGraphics
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers

@testable import Skynet
@testable import SkynetCore

/// The computer behind the relay. It keeps the commands, and each one takes the next answer.
private actor FakeAttachmentRelay: ComputerRelay {
    private(set) var commands: [RemoteCommand] = []
    private var answers: [Result<String, RelayFailure>]

    init(_ answers: [Result<String, RelayFailure>]) { self.answers = answers }

    func send(_ command: RemoteCommand, timeout: Duration) async throws -> Data {
        commands.append(command)
        return Data(try (answers.isEmpty ? .success("{}") : answers.removeFirst()).get().utf8)
    }

    func follow(_ name: String, command: @escaping RelayClient.FollowCommand) async -> RelayClient.Updates {
        RelayClient.Updates { $0.finish() }
    }

    var types: [RemoteCommandType] { commands.map(\.type) }

    func body(_ number: Int) throws -> [String: String] {
        let body = try #require(JSONSerialization.jsonObject(with: commands[number].body) as? [String: Any])
        return body.mapValues { "\($0)" }
    }
}

@MainActor
@Suite final class ComputerAttachmentsLinkTests {
    private let world = World()
    /// The entry empties its draft when nobody holds it, so the suite keeps the panels until the test ends.
    private var openPanels: [ComputerPanels] = []
    private static let begun = Result<String, RelayFailure>.success(#"{"transfer_id":"t1"}"#)
    private static let ended = Result<String, RelayFailure>.success(#"{"media_id":"m1"}"#)
    private static let done = Result<String, RelayFailure>.success("{}")
    private static let hash = "ungWv48Bz-pBQUDeXa4iI7ADYaOWF3qctBD_YfIAFa0"

    private func open(
        _ relay: FakeAttachmentRelay, _ groups: Set<ComputerCommandGroup> = [.attachments, .controls]
    ) throws -> (ComputerPanels, ComputerAttachmentUploads) {
        let panels = ComputerPanels(
            context: ComputerPanelContext(
                computer: World.studio, chatID: "chat", relay: relay, unlock: world.unlock, hasConsent: true),
            // The controls panel reads its state on its own and would take an answer of the test.
            make: { $0 == .attachments ? ComputerPanels.entry($0, $1) : FakePanel(context: $1) })
        panels.update(
            policy: ComputerPolicy(
                highestMode: .supervised, supportedGroups: groups, allowedGroups: groups))
        panels.update(connection: .connected)
        openPanels.append(panels)
        return (panels, try #require(panels.entry(.attachments) as? ComputerAttachmentsEntry).uploads)
    }

    private func makeFile(
        _ name: String = "notes.txt", _ data: Data = Data("abc".utf8), type: String = "text/plain"
    ) throws -> ComputerAttachmentFile {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try data.write(to: url)
        return ComputerAttachmentFile(url: url, name: name, type: type)
    }

    @Test func aFileGoesWithTheRealCommands() async throws {
        let relay = FakeAttachmentRelay([Self.begun, Self.done, Self.ended])
        let (panels, uploads) = try open(relay)
        uploads.add([try makeFile("../a:b.txt")])
        await eventually("ready") { uploads.isReady }
        #expect(panels.context.draftFiles?.mediaIDs == ["m1"])
        #expect(await relay.types == [.attachmentsBegin, .attachmentsPart, .attachmentsEnd])
        #expect(await relay.commands.allSatisfy { $0.chatID == "chat" })
        #expect(try await relay.body(0) == [
            "name": ".._a_b.txt", "media_type": "text/plain", "size": "3", "sha256": Self.hash,
        ])
        #expect(try await relay.body(1) == ["transfer_id": "t1", "index": "0", "data": "YWJj"])
        #expect(try await relay.body(2) == ["transfer_id": "t1"])
        #expect(uploads.items[0].name == "../a:b.txt")
    }

    @Test(arguments: [RelayFailure.answerLost, .unreachable, .offline])
    func aLostAnswerContinuesAtTheSamePart(_ failure: RelayFailure) async throws {
        let relay = FakeAttachmentRelay([
            Self.begun, Self.done, .failure(failure), Self.begun, Self.done, Self.ended,
        ])
        let (panels, uploads) = try open(relay)
        uploads.retryPause = .milliseconds(20)
        uploads.add([try makeFile("a.bin", Data(count: ComputerAttachmentLimits.partBytes + 1))])
        // Only the end of a connection brings an event of a new one.
        if failure == .offline {
            await eventually("the file waits") { uploads.items[0].phase == .waitingForConnection }
            panels.update(connection: .connecting)
            panels.update(connection: .connected)
        }
        await eventually("ready") { uploads.isReady }
        let commands = await relay.commands
        var parts: [String?] = []
        for number in commands.indices where commands[number].type == .attachmentsPart {
            parts.append(try await relay.body(number)["index"])
        }
        #expect(parts == ["0", "1", "1"])
    }

    /// The phone started again, so it does not know the part that the computer waits for.
    @Test func aWrongPartStartsTheFileAgain() async throws {
        let relay = FakeAttachmentRelay([
            Self.begun, .failure(.refused(code: "failed", reason: "wrong_part")), Self.done,
            .success(#"{"transfer_id":"t2"}"#), Self.done, Self.ended,
        ])
        let (_, uploads) = try open(relay)
        uploads.add([try makeFile()])
        await eventually("ready") { uploads.isReady }
        #expect(await relay.types == [
            .attachmentsBegin, .attachmentsPart, .attachmentsCancel,
            .attachmentsBegin, .attachmentsPart, .attachmentsEnd,
        ])
        #expect(try await relay.body(2) == ["transfer_id": "t1"])
        #expect(try await relay.body(4)["transfer_id"] == "t2")
    }

    @Test(arguments: [
        (RelayFailure.refused(code: "failed", reason: "disk_full"), ComputerAttachmentUploads.Phase.failed(.diskFull)),
        (.refused(code: "failed", reason: "unsupported_type"), .failed(.unsupportedType)),
        (.refused(code: "too_large", reason: ""), .failed(.tooLarge)),
        (.limit, .failed(.notSent)),
        (.removed, .failed(.notSent)),
        (.offline, .waitingForConnection),
        (.locked, .locked(.cancelled)),
    ])
    func aRefusalKeepsTheFileInTheDraft(
        _ failure: RelayFailure, _ phase: ComputerAttachmentUploads.Phase
    ) async throws {
        let (_, uploads) = try open(FakeAttachmentRelay([.failure(failure)]))
        uploads.add([try makeFile()])
        await eventually("the file stops") { uploads.items[0].phase == phase }
        #expect(uploads.items.count == 1 && !uploads.isReady)
    }

    @Test(arguments: [
        ("IMG_1.HEIC", "image/heic", UTType.jpeg), ("IMG_1", "application/octet-stream", .jpeg),
        ("IMG_1.bin", "application/octet-stream", .png), ("IMG_1.txt", "text/plain", .jpeg),
        ("IMG_1", "application/octet-stream", .tiff),
    ])
    func aPhotoGoesWithoutItsLocation(name: String, type: String, content: UTType) async throws {
        let relay = FakeAttachmentRelay([Self.begun, Self.done, Self.ended])
        let (_, uploads) = try open(relay)
        uploads.add([try makeFile(name, try photo(content), type: type)])
        await eventually("ready") { uploads.isReady }
        #expect(uploads.items[0].name == "IMG_1.jpg")
        let begin = try await relay.body(0)
        #expect(begin["name"] == "IMG_1.jpg" && begin["media_type"] == "image/jpeg")
        var text = try #require(try await relay.body(1)["data"])
            .replacing("-", with: "+").replacing("_", with: "/")
        text += String(repeating: "=", count: (4 - text.count % 4) % 4)
        let sent = try #require(Data(base64Encoded: text))
        #expect(begin["size"] == "\(sent.count)")
        #expect(try properties(sent)[kCGImagePropertyGPSDictionary] == nil)
    }

    /// Only a clear "no" for the present model stops the image.
    @Test(arguments: [
        (#"{"model":"a","models":[{"model":"b","images":true},{"model":"a","images":false}]}"#, true),
        (#"{"model":"a","models":[{"model":"b","images":false},{"model":"a","images":true}]}"#, false),
        (#"{"model":"a","models":[{"model":"a"}]}"#, false),
        (#"{"model":"a","models":[{"model":"b","images":false}]}"#, false),
        (#"{"models":[{"model":"b","images":false}]}"#, false),
        ("{}", false),
        (nil, false),
    ] as [(String?, Bool)])
    func thePresentModelSaysIfItSeesTheImage(_ answer: String?, _ isUnseen: Bool) async throws {
        let relay = FakeAttachmentRelay([
            answer.map { .success($0) } ?? .failure(.refused(code: "not_supported", reason: ""))
        ])
        let (_, uploads) = try open(relay)
        uploads.add(mediaIDs: ["m1"], names: ["IMG_1.jpg"])
        #expect(await uploads.hasUnseenImage() == isUnseen)
        #expect(await relay.types == [.controlsRead])
        #expect(await relay.commands.first?.chatID == "chat")
    }

    @Test func aDraftWithNoImageOrAComputerWithNoControlsIsNotAsked() async throws {
        let relay = FakeAttachmentRelay([])
        let (_, uploads) = try open(relay)
        uploads.add(mediaIDs: ["m1"], names: ["notes.txt"])
        #expect(await !uploads.hasUnseenImage())
        let (_, others) = try open(relay, [.attachments])
        others.add(mediaIDs: ["m1"], names: ["IMG_1.jpg"])
        #expect(await !others.hasUnseenImage())
        #expect(await relay.types.isEmpty)
    }

    private func photo(_ type: UTType) throws -> Data {
        let space = try #require(CGColorSpace(name: CGColorSpace.sRGB))
        let context = try #require(
            CGContext(
                data: nil, width: 8, height: 8, bitsPerComponent: 8, bytesPerRow: 0, space: space,
                bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let image = try #require(context.makeImage())
        let data = NSMutableData()
        let file = try #require(
            CGImageDestinationCreateWithData(data as CFMutableData, type.identifier as CFString, 1, nil))
        let location: [CFString: Any] = [kCGImagePropertyGPSLatitude: 32.0, kCGImagePropertyGPSLatitudeRef: "N"]
        CGImageDestinationAddImage(file, image, [kCGImagePropertyGPSDictionary: location] as CFDictionary)
        #expect(CGImageDestinationFinalize(file))
        #expect(try properties(data as Data)[kCGImagePropertyGPSDictionary] != nil)
        return data as Data
    }

    private func properties(_ data: Data) throws -> [CFString: Any] {
        let source = try #require(CGImageSourceCreateWithData(data as CFData, nil))
        return try #require(CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any])
    }
}
