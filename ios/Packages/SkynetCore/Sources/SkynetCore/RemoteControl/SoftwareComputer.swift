#if DEBUG
import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// A computer with real keys and encryption, behind the remote control routes of the server, in memory.
/// The app tests and the smoke test pair with it. A release build does not have it.
///
/// As on the real server, a phone sees no id and no pairing before `allow`.
public actor SoftwareComputer: ChatRequestSender, EventStreamConnection {
    public struct Command: Sendable {
        public let type: String
        public let id: String
        public let chatID: String
        public let body: Data
    }

    private struct Phone {
        let deviceKey: Data
        let commandKey: Data
        var id: String { remotePhoneID(deviceKey: deviceKey, commandKey: commandKey) }
    }

    public nonisolated let name: String
    public nonisolated let id: String
    private let account: String
    private let secret: Data
    private let limits: String
    /// Gives the JSON body of the result.
    private let answer: @Sendable (Command, SoftwareComputer) async -> String

    private let key = SoftwareKeySigner()
    private let nonce = randomBytes()
    private var phone: Phone?
    /// The phone that waits for `allow`, and the message for it.
    private var asking: (phone: Phone, result: String)?
    private var pairingCount = 0
    private var pairingID: String { "pairing-\(pairingCount)" }
    private var session: RemoteSession?
    private var opening: (id: Data, key: P256.KeyAgreement.PrivateKey)?
    private var pairings: [EventStream.Continuation] = []
    private var stream: EventStream.Continuation?
    private var frame = 0
    private var sequence = 0

    /// - Parameters:
    ///   - code: The code that the person types.
    ///   - limits: The JSON object `limits` of the message `remote.ready`.
    public init(
        name: String, account: String, code: String, limits: String,
        answer: @escaping @Sendable (Command, SoftwareComputer) async -> String
    ) throws {
        self.name = name
        self.account = account
        self.limits = limits
        self.answer = answer
        secret = try PairingCode(typed: code).secret
        id = remoteComputerID(for: key.publicKey)
    }

    // MARK: Routes

    public func send(_ request: URLRequest) async throws -> (status: Int, body: Data) {
        let path = request.url?.path ?? ""
        switch request.httpMethod {
        case "GET" where path == "/remote-control/computers":
            var row: [String: Any] = ["name": name, "removal_id": "row", "paired": phone != nil]
            if phone != nil {
                row.merge([
                    "id": id, "pairing_id": pairingID, "platform": "mac", "enabled": true,
                    "last_seen_at": Date.now.ISO8601Format(),
                ]) { $1 }
            }
            return (200, try JSONSerialization.data(withJSONObject: [row]))
        case "DELETE" where phone != nil && path == "/remote-control/phones/\(pairingID)":
            phone = nil
            return (204, Data())
        case "POST" where path == "/remote-control/computers/\(id)/commands":
            let texts = try JSONDecoder().decode([String: [String]].self, from: request.httpBody ?? Data())
            for text in texts["messages"] ?? [] { try await receive(text) }
            return (202, Data())
        default:
            return (404, Data())
        }
    }

    public func open(_ request: URLRequest) async throws -> EventStream {
        let (events, continuation) = EventStream.makeStream()
        if request.url?.path == "/remote-control/pairing" {
            pairings.append(continuation)
            emit(offer, to: continuation)
        } else {
            guard phone != nil else { throw EventStreamError.status(404, code: "remote.not_paired") }
            stream = continuation
            continuation.yield(ServerSentEvent(name: "ready", data: #"{"computer_online":true}"#, lastEventID: ""))
            if request.value(forHTTPHeaderField: "Last-Event-ID") == nil { startSession() }
        }
        return events
    }

    /// The person chooses "Allow". The server knows the phone before the phone hears of it.
    public func allow() {
        guard let (phone, result) = asking else { return }
        asking = nil
        self.phone = phone
        pairingCount += 1
        for pairing in pairings { emit(result, to: pairing) }
    }

    /// Sends signed events to the phone.
    public func sendEvents(_ events: [String]) async throws {
        guard let session, let phone else { return }
        let body = "{\"events\":[\(events.joined(separator: ","))]}"
        sequence += 1
        var bytes = CanonicalBytes("skynet-remote/message/events")
        bytes.add(session.version)
        bytes.add(id)
        bytes.add(phone.id)
        bytes.add(session.sessionID)
        bytes.add(sequence)
        bytes.add(Data(SHA256.hash(data: Data(body.utf8))))
        let signature = try await key.signature(for: bytes.data)
        try await send(
            "remote.events", [("sequence", .integer(sequence)), ("signature", .string(signature.base64URL))],
            body: body)
    }

    // MARK: Messages

    private func receive(_ text: String) async throws {
        struct Kind: Decodable { let kind: String }
        switch try? JSONDecoder().decode(Kind.self, from: Data(text.utf8)).kind {
        case "pair.request": try pair(text)
        case "session.answer": try await finishSession(text)
        default: try await run(text)
        }
    }

    private var offer: String {
        let commitment = PairingCrypto.commitment(nonce: nonce, computerKey: key.publicKey)
        let data = PairingCrypto.offerBytes(
            versions: remoteControlVersions, account: account, computerID: id, computerKey: key.publicKey,
            commitment: commitment)
        return encodeWire(
            "pair.offer",
            [
                ("versions", .array(remoteControlVersions.map(WireValue.integer))), ("account", .string(account)),
                ("computer_id", .string(id)), ("computer_key", .string(key.publicKey.base64URL)),
                ("commitment", .string(commitment.base64URL)), ("mac", mac(data)),
            ])
    }

    private func mac(_ data: Data) -> WireValue {
        .string(PairingCrypto.mac(secret: secret, role: .computer, data: data).base64URL)
    }

    private func pair(_ request: String) throws {
        var fields = try WireFields(request, kind: "pair.request")
        let values = PairingValues(
            computerVersions: remoteControlVersions, phoneVersions: try fields.versions(), version: 1,
            account: account, computerID: id, computerKey: key.publicKey,
            commitment: PairingCrypto.commitment(nonce: nonce, computerKey: key.publicKey),
            phoneName: try fields.string("phone_name"), deviceKey: try fields.publicKey("device_key"),
            commandKey: try fields.publicKey("command_key"), phoneNonce: try fields.bytes("phone_nonce", count: 32))
        try PairingCrypto.check(
            fields.bytes("mac", count: 32), secret: secret, role: .phone, data: values.requestBytes)
        let transcript = values.transcript(computerNonce: nonce)
        let reveal = encodeWire(
            "pair.reveal",
            [
                ("computer_nonce", .string(nonce.base64URL)),
                ("mac", mac(PairingCrypto.revealBytes(transcript: transcript))),
            ])
        let result = encodeWire(
            "pair.result",
            [
                ("decision", .string("allowed")),
                ("mac", mac(PairingCrypto.resultBytes(transcript: transcript, decision: "allowed"))),
            ])
        asking = (Phone(deviceKey: values.deviceKey, commandKey: values.commandKey), result)
        for pairing in pairings { emit(reveal, to: pairing) }
    }

    private func startSession() {
        guard let phone else { return }
        let (sessionID, oneTimeKey) = (randomBytes(), P256.KeyAgreement.PrivateKey())
        opening = (sessionID, oneTimeKey)
        emit(
            encodeWire(
                "session.hello",
                [
                    ("versions", .array(remoteControlVersions.map(WireValue.integer))),
                    ("computer_id", .string(id)), ("phone_id", .string(phone.id)),
                    ("session_id", .string(sessionID.base64URL)),
                    ("one_time_key", .string(oneTimeKey.publicKey.x963Representation.base64URL)),
                ]), to: stream)
    }

    private func finishSession(_ text: String) async throws {
        guard let phone, let opening else { return }
        var fields = try WireFields(text, kind: "session.answer")
        let values = SessionValues(
            computerVersions: remoteControlVersions, phoneVersions: try fields.versions(), version: 1,
            computerID: id, phoneID: phone.id, computerKey: key.publicKey, deviceKey: phone.deviceKey,
            commandKey: phone.commandKey, sessionID: opening.id,
            computerOneTimeKey: opening.key.publicKey.x963Representation,
            phoneOneTimeKey: try fields.publicKey("one_time_key"))
        try verifyRemoteSignature(
            try fields.bytes("signature", count: 64), of: values.signatureBytes(role: .phone),
            publicKey: phone.deviceKey)
        session = try RemoteSession(
            values: values, role: .computer, oneTimeKey: opening.key,
            deadline: Deadline(seconds: RemoteSession.maxSeconds, clock: .system))
        sequence = 0
        let signature = try await key.signature(for: values.signatureBytes(role: .computer))
        emit(
            encodeWire(
                "session.finish",
                [("session_id", .string(opening.id.base64URL)), ("signature", .string(signature.base64URL))]),
            to: stream)
        let time = Int(Date.now.timeIntervalSince1970)
        try await send(
            "remote.ready", [],
            body: "{\"time\":\(time),\"app_version\":\"1.0.0\",\"features\":[],\"limits\":\(limits)}")
    }

    private func run(_ text: String) async throws {
        guard let plaintext = try await session?.open(text).body,
            let end = plaintext.firstIndex(of: UInt8(ascii: "\n"))
        else { return }
        var head = try WireFields(String(decoding: plaintext[..<end], as: UTF8.self), kind: "remote.command")
        let command = Command(
            type: try head.string("type"), id: try head.string("command_id"), chatID: try head.string("chat_id"),
            body: Data(plaintext[(end + 1)...]))
        let body = await answer(command, self)
        try await send(
            "remote.result",
            [
                ("command_id", .string(command.id)), ("type", .string(command.type)), ("code", .string("ok")),
                ("reason", .string("")), ("message", .string("")),
            ], body: body)
    }

    private func send(_ kind: String, _ head: [(String, WireValue)], body: String) async throws {
        guard let session else { return }
        var line = encodeWire(kind, head)
        // The wire values of the handshake have no Boolean.
        if kind == "remote.result" { line = line.dropLast() + ",\"repeated\":false}" }
        // Part 1 of 1.
        let part = Data([0, 0, 0, 1, 0, 0, 0, 1])
        emit(try await session.seal(type: kind, body: part + Data((line + "\n" + body).utf8)), to: stream)
    }

    private func emit(_ text: String, to stream: EventStream.Continuation?) {
        frame += 1
        let data = (try? JSONEncoder().encode(["computer_id": id, "text": text])) ?? Data()
        stream?.yield(
            ServerSentEvent(name: "message", data: String(decoding: data, as: UTF8.self), lastEventID: String(frame)))
    }
}

private func randomBytes() -> Data { SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) } }
#endif
