import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// A message from the computer after all checks.
public enum RemoteIncoming: Sendable {
    /// The first message of a session. Commands work after it.
    case ready(RemoteLimits, appVersion: String, features: [String])
    case result(RemoteResult)
    /// The JSON array under `events` has the same order as the list. It holds the
    /// fields that `RemoteEvent` does not read, such as a snapshot.
    case events([RemoteEvent], json: Data)
}

/// The phone side of one session: signs commands, and checks what the computer sends.
///
/// Send the texts of `send` in the order in which the calls return. Give each text
/// to `receive` in the order of its arrival, and wait for the call before the next one.
public actor RemoteChannel {
    static let commandMilliseconds = 60_000
    static let maxParts = 64
    private static let partHeaderBytes = 8

    private let session: RemoteSession
    private let computer: PairedComputer
    private let phoneID: String
    private let deviceKey: any RemoteKeySigner
    private let commandKey: any RemoteKeySigner
    private let clock: RemoteClock
    /// The time of the computer in milliseconds, and the steady clock of the phone when it came.
    private var start: (computerTime: Int, steady: TimeInterval)?
    private var features: [String] = []
    private var counter = 0
    private var sequence = 0
    private var parts: [Data] = []
    private var isBroken = false
    private var lastSend: Task<Void, Never>?

    public init(
        session: RemoteSession, computer: PairedComputer, deviceKey: any RemoteKeySigner,
        commandKey: any RemoteKeySigner
    ) {
        self.init(
            session: session, computer: computer, deviceKey: deviceKey, commandKey: commandKey, clock: .system)
    }

    /// Only tests choose the clock.
    init(
        session: RemoteSession, computer: PairedComputer, deviceKey: any RemoteKeySigner,
        commandKey: any RemoteKeySigner, clock: RemoteClock
    ) {
        self.session = session
        self.computer = computer
        self.deviceKey = deviceKey
        self.commandKey = commandKey
        phoneID = remotePhoneID(deviceKey: deviceKey.publicKey, commandKey: commandKey.publicKey)
        self.clock = clock
    }

    /// Signs and encrypts one command. The command key can ask the person.
    ///
    /// - Throws: `updateComputer` when the command needs a feature that the computer does not list.
    ///
    /// The counter is in the signature, so the next command waits until this one is signed.
    public func send(_ command: RemoteCommand) async throws -> String {
        let previous = lastSend
        let next = Task {
            await previous?.value
            return try await self.seal(command)
        }
        lastSend = Task { _ = await next.result }
        return try await next.value
    }

    private func seal(_ command: RemoteCommand) async throws -> String {
        guard let start else { throw RemoteControlError.wrongState }
        // The computer refuses a field that it does not know, so an older one must not get it.
        guard command.feature.map(features.contains) ?? true else { throw RemoteControlError.updateComputer }
        // The date of the phone can be wrong, so only its steady clock counts.
        let elapsed = Int((clock.steady() - start.steady) * 1000)
        let expiresAt = start.computerTime + elapsed + Self.commandMilliseconds
        let number = counter + 1
        let signed = command.signedBytes(
            version: session.version, computerID: computer.computerID, phoneID: phoneID,
            sessionID: session.sessionID, counter: number, expiresAt: expiresAt)
        let signature = try await (command.type.usesDeviceKey ? deviceKey : commandKey).signature(for: signed)
        counter = number
        return try await session.seal(
            type: command.type.rawValue,
            body: command.plaintext(counter: number, expiresAt: expiresAt, signature: signature))
    }

    /// Reads one text from the computer. Returns `nil` when more parts of the message must come, for a batch that
    /// the phone had before, and for a text with a counter that is not higher than the last one.
    ///
    /// - Throws: After `eventsMissing` the session cannot go on. Open a new session, and follow the chat and
    ///   the list again from the last event id that came before the gap.
    public func receive(_ text: String) async throws -> RemoteIncoming? {
        guard !isBroken else { throw RemoteControlError.eventsMissing }
        let message: RemoteMessage
        do {
            message = try await session.open(text)
        } catch RemoteControlError.replayed {
            return nil
        }
        // Another text can come in while this one waits for the session.
        guard !isBroken else { throw RemoteControlError.eventsMissing }
        guard let whole = try join(message) else { return nil }
        guard let end = whole.firstIndex(of: UInt8(ascii: "\n")) else { throw RemoteControlError.malformed }
        let head = Data(whole[..<end])
        let body = Data(whole[(end + 1)...])
        guard try decode(Kind.self, head).kind == message.type else { throw RemoteControlError.malformed }
        switch message.type {
        case "remote.ready":
            guard start == nil else { throw RemoteControlError.wrongState }
            let ready = try decode(Ready.self, body)
            start = (ready.time, clock.steady())
            features = ready.features
            return .ready(ready.limits, appVersion: ready.app_version, features: ready.features)
        case "remote.result":
            return .result(try result(head: decode(ResultHead.self, head), body: body))
        case "remote.events":
            guard try isNewBatch(decode(EventsHead.self, head), body: body) else { return nil }
            return .events(try decode(Events.self, body).events, json: body)
        default:
            throw RemoteControlError.malformed
        }
    }

    /// Joins the parts of a message. Each part has its number, the count, and the bytes.
    private func join(_ message: RemoteMessage) throws -> Data? {
        guard message.body.count > Self.partHeaderBytes else { throw RemoteControlError.malformed }
        let bytes = Data(message.body)
        let number = bytes.prefix(4).reduce(0) { $0 << 8 | Int($1) }
        let count = bytes.dropFirst(4).prefix(4).reduce(0) { $0 << 8 | Int($1) }
        if number == 1 { parts = [] }
        guard number == parts.count + 1, number <= count, count <= Self.maxParts, number == 1 || message.missed == 0
        else {
            isBroken = true
            throw RemoteControlError.eventsMissing
        }
        parts.append(Data(bytes.dropFirst(Self.partHeaderBytes)))
        guard number == count else { return nil }
        defer { parts = [] }
        return Data(parts.joined())
    }

    /// Refuses a batch that is changed, missing or out of order. Returns `false` for a repeat.
    private func isNewBatch(_ head: EventsHead, body: Data) throws -> Bool {
        guard head.sequence > 0 else { throw RemoteControlError.malformed }
        var bytes = CanonicalBytes("skynet-remote/message/events")
        bytes.add(session.version)
        bytes.add(computer.computerID)
        bytes.add(phoneID)
        bytes.add(session.sessionID)
        bytes.add(head.sequence)
        bytes.add(Data(SHA256.hash(data: body)))
        try verifyRemoteSignature(
            Data(strictBase64URL: head.signature), of: bytes.data, publicKey: computer.computerKey)
        guard head.sequence > sequence else { return false }
        guard head.sequence == sequence + 1 else {
            isBroken = true
            throw RemoteControlError.eventsMissing
        }
        sequence += 1
        return true
    }

    private func result(head: ResultHead, body: Data) -> RemoteResult {
        // A newer computer can have a code that this app does not know.
        let error = head.code == "ok" ? nil : RemoteControlError(rawValue: head.code) ?? .failed
        return RemoteResult(
            commandID: head.command_id, type: head.type, error: error, reason: head.reason, message: head.message,
            isRepeated: head.repeated, body: body)
    }

    private func decode<Value: Decodable>(_ type: Value.Type, _ data: Data) throws -> Value {
        do {
            return try JSONDecoder().decode(type, from: data)
        } catch {
            throw RemoteControlError.malformed
        }
    }
}

private struct Kind: Decodable { let kind: String }

private struct Ready: Decodable {
    let time: Int
    let app_version: String
    let limits: RemoteLimits
    let features: [String]
}

private struct ResultHead: Decodable {
    let command_id, type, code, reason, message: String
    let repeated: Bool
}

private struct EventsHead: Decodable {
    let sequence: Int
    let signature: String
}

private struct Events: Decodable { let events: [RemoteEvent] }
