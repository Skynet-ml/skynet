import Foundation

@testable import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// A computer with real keys and real encryption behind a relay in memory.
actor EncryptedComputer: RemoteRoute {
    struct Received: Sendable {
        let type: String
        let commandID: String
        let chatID: String
        let body: [String: String]
    }

    private let vectors = RemoteVectors.shared
    private var stream: AsyncThrowingStream<RelayFrame, any Error>.Continuation?
    private var session: RemoteSession?
    private var sequence = 0
    private var frame = 0
    private(set) var received: [Received] = []
    private(set) var finishKey = "computer"
    /// The JSON body of the result for a command, or nil for no result.
    private var answer: @Sendable (Received) -> String? = { _ in "{}" }

    func setAnswer(_ answer: @escaping @Sendable (Received) -> String?) { self.answer = answer }
    func signFinish(with key: String) { finishKey = key }

    func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        let (new, continuation) = AsyncThrowingStream<RelayFrame, any Error>.makeStream()
        stream = continuation
        continuation.yield(.computerOnline(true))
        if lastEventID == nil { emit(vectors.session.hello) }
        return new
    }

    func post(_ batch: [Data]) async throws {
        for data in batch {
            let text = String(decoding: data, as: UTF8.self)
            if text.contains("\"session.answer\"") { try await start(answer: text) } else { try await run(text) }
        }
    }

    func restart() { emit(vectors.session.hello) }

    private func emit(_ text: String) {
        frame += 1
        stream?.yield(.message(id: String(frame), body: Data(text.utf8)))
    }

    private func start(answer: String) async throws {
        var fields = try WireFields(answer, kind: "session.answer")
        _ = try fields.versions()
        let sessionID = try fields.bytes("session_id", count: 32)
        let values = vectors.sessionValues(phoneOneTimeKey: try fields.publicKey("one_time_key"))
        try verifyRemoteSignature(
            try fields.bytes("signature", count: 64), of: values.signatureBytes(role: .phone),
            publicKey: vectors.publicKey("device"))
        session = try vectors.computerSession(phoneOneTimeKey: values.phoneOneTimeKey)
        sequence = 0
        let signature = try await vectors.signer(finishKey).signature(for: values.signatureBytes(role: .computer))
        emit(
            encodeWire(
                "session.finish",
                [("session_id", .string(sessionID.base64URL)), ("signature", .string(signature.base64URL))]))
        let limits = """
            {"all_chats":true,"folders":[],"highest_mode":"supervised","groups":[],"session_approval":false}
            """
        try await send(
            "remote.ready", head: [],
            body: "{\"time\":1000,\"app_version\":\"1.0.0\",\"features\":[],\"limits\":\(limits)}")
    }

    private func send(_ kind: String, head: [(String, WireValue)], body: String) async throws {
        guard let session else { return }
        let part = Data([0, 0, 0, 1, 0, 0, 0, 1])
        var line = encodeWire(kind, head)
        // The wire values of the handshake have no Boolean.
        if kind == "remote.result" { line = line.dropLast() + ",\"repeated\":false}" }
        emit(try await session.seal(type: kind, body: part + Data((line + "\n" + body).utf8)))
    }

    private func run(_ text: String) async throws {
        guard let plaintext = try await session?.open(text).body else { return }
        let end = plaintext.firstIndex(of: UInt8(ascii: "\n"))!
        var head = try WireFields(String(decoding: plaintext[..<end], as: UTF8.self), kind: "remote.command")
        let command = Received(
            type: try head.string("type"), commandID: try head.string("command_id"), chatID: try head.string("chat_id"),
            body: (try? JSONDecoder().decode([String: String].self, from: Data(plaintext[(end + 1)...]))) ?? [:])
        received.append(command)
        guard let body = answer(command) else { return }
        try await result(of: command, body: body)
    }

    func result(of command: Received, body: String = "{}", code: String = "ok", reason: String = "") async throws {
        try await send(
            "remote.result",
            head: [
                ("command_id", .string(command.commandID)), ("type", .string(command.type)), ("code", .string(code)),
                ("reason", .string(reason)), ("message", .string("")),
            ], body: body)
    }

    func events(_ json: String...) async throws {
        guard let session else { return }
        let body = "{\"events\":[\(json.joined(separator: ","))]}"
        sequence += 1
        var bytes = CanonicalBytes("skynet-remote/message/events")
        bytes.add(session.version)
        bytes.add(vectors.pairing.computer_id)
        bytes.add(vectors.pairing.phone_id)
        bytes.add(session.sessionID)
        bytes.add(sequence)
        bytes.add(Data(SHA256.hash(data: Data(body.utf8))))
        let signature = try await vectors.signer("computer").signature(for: bytes.data)
        try await send(
            "remote.events",
            head: [("sequence", .integer(sequence)), ("signature", .string(signature.base64URL))], body: body)
    }
}
