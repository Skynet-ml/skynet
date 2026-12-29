import Foundation
import Testing

@testable import SkynetCore

private let vectors = RemoteVectors.shared
private let messages = ProtocolVectors.shared

/// The message vectors that Python made.
private struct ProtocolVectors: Decodable, Sendable {
    struct Command: Decodable, Sendable {
        let type, group, key, body, signed_bytes, plaintext, result: String
        let ids, optional_ids: [String]
        let consent: Bool
    }

    struct Approval: Decodable, Sendable {
        let request: RemoteApproval
        let hash: String
        let largest_repeats: Int
        let largest_hash: String
    }

    struct Row: Decodable, Sendable {
        let name: String
        let texts, expected: [String]
    }

    let now: Int
    let max_command_body_bytes: Int
    let codes: [String]
    let commands: [Command]
    let approval: Approval
    let from_computer: [Row]

    static let shared: ProtocolVectors = {
        do {
            let data = try Data(contentsOf: RemoteVectors.folder.appendingPathComponent("protocol.json"))
            return try JSONDecoder().decode(ProtocolVectors.self, from: data)
        } catch {
            fatalError("Cannot read the vectors: \(error)")
        }
    }()
}

/// Counts the signatures, and can wait like a question to the person.
private actor CountingSigner: RemoteKeySigner {
    nonisolated let publicKey: Data
    private let key: SoftwareKeySigner
    private let delay: Duration
    private(set) var count = 0

    init(_ name: String, delay: Duration = .zero) throws {
        key = try vectors.signer(name)
        publicKey = key.publicKey
        self.delay = delay
    }

    func signature(for data: Data) async throws -> Data {
        count += 1
        try await Task.sleep(for: delay)
        return try await key.signature(for: data)
    }
}

private struct SwiftCommands: Codable {
    let warning, text: String
    let texts: [String]
}

@Suite(.serialized) struct RemoteChannelTests {
    private func phoneSession() async throws -> RemoteSession {
        let phone = try vectors.phoneHandshake()
        _ = try await phone.answer(to: vectors.session.hello)
        return try await phone.finish(with: vectors.session.finish)
    }

    private func channel(
        deviceKey: (any RemoteKeySigner)? = nil, commandKey: (any RemoteKeySigner)? = nil,
        clock: RemoteClock = .system
    ) async throws -> RemoteChannel {
        RemoteChannel(
            session: try await phoneSession(), computer: vectors.pairedComputer,
            deviceKey: try deviceKey ?? vectors.signer("device"),
            commandKey: try commandKey ?? vectors.signer("command"), clock: clock)
    }

    /// The first text of the row "start" is `remote.ready`.
    private var readyText: String { messages.from_computer.first { $0.name == "start" }!.texts[0] }

    /// Reads the head of a command as the computer does.
    private func head(of text: String, with computer: RemoteSession) async throws -> WireFields {
        let line = try await computer.open(text).body.prefix { $0 != UInt8(ascii: "\n") }
        return try WireFields(String(decoding: line, as: UTF8.self), kind: "remote.command")
    }

    @Test func theListIsTheListOfPython() {
        #expect(RemoteCommandType.allCases.map(\.rawValue) == messages.commands.map(\.type))
        for command in messages.commands {
            let type = RemoteCommandType(rawValue: command.type)
            #expect(type?.group == command.group)
            #expect(type?.usesDeviceKey == (command.key == "device"))
            #expect(type?.needsServer == command.consent, "\(command.type)")
            #expect(type.map { Set($0.ids.map(\.rawValue)) } == Set(command.ids), "\(command.type)")
            #expect(type.map { Set($0.optionalIDs.map(\.rawValue)) } == Set(command.optional_ids), "\(command.type)")
        }
        #expect(Set(RemoteControlError.allCases.map(\.rawValue) + ["ok"]) == Set(messages.codes))
    }

    @Test func signedBytesAreThoseOfPython() throws {
        for vector in messages.commands {
            let type = try #require(RemoteCommandType(rawValue: vector.type))
            func id(_ id: RemoteCommandType.ID) -> String { type.ids.contains(id) ? "\(id.rawValue)-1" : "" }
            let command = try RemoteCommand(
                type, chatID: id(.chat), turnID: id(.turn), callID: id(.call), body: Data(vector.body.utf8),
                idBytes: RemoteVectors.testBytes("command \(vector.type)", count: 16))
            let expiresAt = messages.now + RemoteChannel.commandMilliseconds
            let signed = command.signedBytes(
                version: 1, computerID: vectors.pairing.computer_id, phoneID: vectors.pairing.phone_id,
                sessionID: Data(hex: vectors.session.session_id), counter: 1, expiresAt: expiresAt)
            #expect(signed.hex == vector.signed_bytes)
            let line = String(vector.plaintext.prefix { $0 != "\n" })
            var fields = try WireFields(line, kind: "remote.command")
            let signature = try fields.bytes("signature", count: 64)
            try verifyRemoteSignature(signature, of: signed, publicKey: vectors.publicKey(vector.key))
            let made = command.plaintext(counter: 1, expiresAt: expiresAt, signature: signature)
            #expect(String(decoding: made, as: UTF8.self) == vector.plaintext)
        }
    }

    @Test func aCommandNeedsItsIDs() throws {
        #expect(throws: RemoteControlError.malformed) { try RemoteCommand(.chatsSend) }
        #expect(throws: RemoteControlError.malformed) { try RemoteCommand(.chatsStop, chatID: "c") }
        #expect(throws: RemoteControlError.malformed) { try RemoteCommand(.chatsList, chatID: "c") }
        #expect(try RemoteCommand(.gitStatus, chatID: "c", body: ["folder_id": "f"]).chatID == "c")
        #expect(try RemoteCommand(.chatsList).id != RemoteCommand(.chatsList).id)
    }

    @Test func aBodyThatIsTooLargeIsRefusedBeforeTheSignature() throws {
        #expect(RemoteCommand.maxBodyBytes == messages.max_command_body_bytes)
        let empty = try RemoteCommand(.chatsSteer, chatID: "c", turnID: "t", body: ["text": ""])
        let room = RemoteCommand.maxBodyBytes - empty.body.count
        // Each of these characters has 3 bytes.
        let text = String(repeating: "\u{4e2d}", count: room / 3) + String(repeating: "a", count: room % 3)
        _ = try RemoteCommand(.chatsSteer, chatID: "c", turnID: "t", body: ["text": text])
        #expect(throws: RemoteControlError.tooLarge) {
            try RemoteCommand(.chatsSteer, chatID: "c", turnID: "t", body: ["text": text + "a"])
        }
        let part = Data(count: RemoteCommand.maxFilePartBytes).base64URL
        _ = try RemoteCommand(.attachmentsPart, body: ["transfer_id": "t", "data": part])
    }

    @Test func anApprovalIsMadeOnlyFromTheRequestOnTheScreen() throws {
        let approval = messages.approval.request
        #expect(approval.hash == messages.approval.hash)
        #expect(throws: RemoteControlError.wrongState) {
            try RemoteCommand(.chatsApprove, chatID: "c", turnID: "t", callID: "a", body: ["request_hash": "x"])
        }
        let command = try RemoteCommand.approve(approval, chatID: "chat-1")
        #expect(command.type == .chatsApprove)
        #expect(String(decoding: command.body, as: UTF8.self) == "{\"request_hash\":\"\(messages.approval.hash)\"}")
        #expect(try RemoteCommand.approve(approval, chatID: "c", forSession: true).type == .controlsApproveSession)
    }

    @Test func aRequestThatIsTooLargeCannotBeApproved() throws {
        func request(repeats: Int, complete: Bool = true) throws -> RemoteApproval {
            let old = messages.approval.request
            let fields: [String: Any] = [
                "turn_id": old.turnID, "call_id": old.callID, "kind": old.kind, "tool": old.tool, "title": old.title,
                "detail": old.detail, "reason": old.reason, "folder_id": old.folderID, "folder_name": old.folderName,
                "arguments": String(repeating: "\u{1f4f1}", count: repeats), "choices": old.choices,
                "session_warning": old.sessionWarning, "complete": complete,
                "subagent": ["id": old.subagent?.id, "name": old.subagent?.name],
            ]
            return try JSONDecoder().decode(
                RemoteApproval.self, from: JSONSerialization.data(withJSONObject: fields))
        }
        let most = messages.approval.largest_repeats
        #expect(try request(repeats: most).hash == messages.approval.largest_hash)
        _ = try RemoteCommand.approve(request(repeats: most), chatID: "c")
        #expect(throws: RemoteControlError.tooLargeToShow) {
            try RemoteCommand.approve(request(repeats: most + 1), chatID: "c")
        }
        #expect(throws: RemoteControlError.tooLargeToShow) {
            try RemoteCommand.approve(request(repeats: 1, complete: false), chatID: "c")
        }
    }

    @Test(arguments: messages.from_computer)
    private func readsWhatTheComputerSends(_ row: ProtocolVectors.Row) async throws {
        let phone = try await channel()
        var said: [String] = []
        for text in row.texts {
            do {
                switch try await phone.receive(text) {
                case .ready: said.append("remote.ready")
                case .result: said.append("remote.result")
                case .events: said.append("remote.events")
                case nil: said.append("")
                }
            } catch let error as RemoteControlError {
                said.append(error.rawValue)
            }
        }
        #expect(said == row.expected)
    }

    @Test func readsTheFieldsOfResultsAndEvents() async throws {
        let phone = try await channel()
        var incoming: [RemoteIncoming] = []
        for text in messages.from_computer.first(where: { $0.name == "start" })!.texts {
            if let message = try await phone.receive(text) { incoming.append(message) }
        }
        guard case .ready(let limits, let version, let features) = incoming[0], case .result(let snapshot) = incoming[1],
            case .result(let refused) = incoming[2], case .events(let events, _) = incoming[3]
        else {
            Issue.record("Other messages")
            return
        }
        #expect(version == "1.0.0")
        #expect(features.isEmpty)
        #expect(limits.highestMode == "supervised")
        struct Snapshot: Decodable { let approvals: [RemoteApproval] }
        #expect(snapshot.error == nil)
        #expect(try JSONDecoder().decode(Snapshot.self, from: snapshot.body).approvals == [messages.approval.request])
        #expect(refused.error == .failed)
        #expect(refused.reason == "branch_exists")
        #expect(events.first?.type == "chat.event")
        #expect(events.first { $0.type == "chat.answered" }?.device == "text")
        let output = events.first { $0.type == "terminal.output" }
        #expect(output?.skipped == 1)
        #expect(output?.data == "text")
        #expect(output?.shellID == "id-1")
        let queue = events.first { $0.type == "chat.queue" }?.queue
        #expect(queue?.held == true)
        #expect(queue?.messages.first?.id == "id-1")
        #expect(queue?.messages.first?.permissionMode == "supervised")
        #expect(events.contains { $0.type == "chat.removed" && $0.chatID == "id-1" })
        let progress = events.first { $0.type == "new_chat.progress" }
        #expect(progress?.clientTurnID == "id-1")
        #expect(progress?.step == "clone")
    }

    @Test func readsTheStateOfACommand() throws {
        let sample = try #require(messages.commands.first { $0.type == "command.status" })
        let read = try JSONDecoder().decode(RemoteCommandStatus.self, from: Data(sample.result.utf8))
        #expect(read.state == .done)
        #expect(read.ids?["turn_id"] == "id-1")
        let short = Data("{\"state\":\"not_known\"}".utf8)
        #expect(try JSONDecoder().decode(RemoteCommandStatus.self, from: short).state == .notKnown)
        let command = try RemoteCommand(.chatsQueue, chatID: "c", body: ["client_turn_id": "t", "text": "x"])
        let question = try RemoteCommand.status(of: command)
        #expect(question.type == .commandStatus)
        #expect(String(decoding: question.body, as: UTF8.self) == "{\"command_id\":\"\(command.id)\"}")
        #expect(question.id != command.id)
    }

    @Test func aNewFieldGoesOnlyToAComputerThatListsIt() async throws {
        let phone = try await channel()
        _ = try await phone.receive(readyText)
        let command = try RemoteCommand(.chatsCompact, chatID: "c", body: ["focus": "tests"], feature: "compact_focus")
        await #expect(throws: RemoteControlError.updateComputer) { try await phone.send(command) }
        // The refused command used no counter.
        var head = try await head(of: phone.send(RemoteCommand(.chatsList)), with: vectors.computerSession())
        #expect(try head.integer("counter") == 1)
    }

    @Test func noCommandBeforeTheTimeOfTheComputer() async throws {
        let phone = try await channel()
        await #expect(throws: RemoteControlError.wrongState) { try await phone.send(RemoteCommand(.chatsList)) }
    }

    @Test func aWrongClockOfThePhoneDoesNotMatter() async throws {
        let time = TestClock()
        time.wall = 0
        let phone = try await channel(clock: time.clock)
        _ = try await phone.receive(readyText)
        time.steady += 10
        time.wall = 9_999_999
        let text = try await phone.send(RemoteCommand(.chatsList))
        var head = try await head(of: text, with: vectors.computerSession())
        #expect(try head.integer("expires_at") == messages.now + 10_000 + 60_000)
    }

    @Test func eachCommandUsesItsKey() async throws {
        let device = try CountingSigner("device")
        let person = try CountingSigner("command")
        let phone = try await channel(deviceKey: device, commandKey: person)
        _ = try await phone.receive(readyText)
        _ = try await phone.send(RemoteCommand(.chatsStop, chatID: "c", turnID: "t"))
        #expect(await (device.count, person.count) == (1, 0))
        _ = try await phone.send(RemoteCommand(.chatsCompact, chatID: "c"))
        #expect(await (device.count, person.count) == (1, 1))
    }

    @Test func aCommandWaitsForTheQuestionBeforeIt() async throws {
        let phone = try await channel(commandKey: CountingSigner("command", delay: .milliseconds(100)))
        _ = try await phone.receive(readyText)
        async let slow = phone.send(RemoteCommand(.chatsCompact, chatID: "c"))
        try await Task.sleep(for: .milliseconds(20))
        async let quick = phone.send(RemoteCommand(.chatsList))
        let computer = try vectors.computerSession()
        for (number, text) in try await [slow, quick].enumerated() {
            var head = try await head(of: text, with: computer)
            #expect(try head.integer("counter") == number + 1)
        }
    }

    @Test func aRepeatHasTheSameIDAndBody() async throws {
        let phone = try await channel()
        _ = try await phone.receive(readyText)
        let command = try RemoteCommand(.chatsSend, chatID: "c", body: ["client_turn_id": "t", "text": "x"])
        let computer = try vectors.computerSession()
        var bodies: Set<Data> = []
        for _ in 0..<2 {
            let plaintext = try await computer.open(phone.send(command)).body
            let end = try #require(plaintext.firstIndex(of: UInt8(ascii: "\n")))
            bodies.insert(Data(plaintext[(end + 1)...]))
            var head = try WireFields(String(decoding: plaintext[..<end], as: UTF8.self), kind: "remote.command")
            #expect(try head.string("command_id") == command.id)
        }
        #expect(bodies.count == 1)
    }

    /// Set `WRITE_SWIFT_VECTORS=1` to make the file again. The Python tests read it.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["WRITE_SWIFT_VECTORS"] == "1"))
    func writeCommands() async throws {
        let time = TestClock()
        let phone = try await channel(clock: time.clock)
        _ = try await phone.receive(readyText)
        let text = "\u{5e9}\u{5dc}\u{5d5}\u{5dd} / \"Swift\" \u{1f4f1}\n"
        struct Commit: Encodable {
            struct File: Encodable { let path, hash: String }
            let folder_id, branch, commit, remote_key, message: String
            let files: [File]
        }
        let commit = Commit(
            folder_id: "folder-1", branch: "feat/a", commit: String(repeating: "1", count: 40), remote_key: "remote-1",
            message: "fix: a\n\nb", files: [.init(path: "src/a b.py", hash: String(repeating: "0", count: 64))])
        let commands = [
            try RemoteCommand(.chatsList),
            try RemoteCommand(.chatsSend, chatID: "chat-1", body: ["client_turn_id": "t", "text": text]),
            try RemoteCommand.approve(messages.approval.request, chatID: "chat-1"),
            try RemoteCommand(.gitCommit, body: commit),
        ]
        var texts: [String] = []
        for command in commands { texts.append(try await phone.send(command)) }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let made = SwiftCommands(
            warning: "TEST KEYS ONLY. Everybody can make these private keys again.", text: text, texts: texts)
        try (encoder.encode(made) + Data("\n".utf8))
            .write(to: RemoteVectors.folder.appendingPathComponent("protocol-swift.json"), options: .atomic)
    }
}
