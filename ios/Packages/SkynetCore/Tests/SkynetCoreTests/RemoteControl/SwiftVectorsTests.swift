import Foundation
import Testing

@testable import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

private let vectors = RemoteVectors.shared

/// One pairing and one session where Swift made each message but the offer and
/// the hello. The Python tests read this file.
private struct SwiftVectors: Codable {
    struct Message: Codable {
        let type, body, wire: String
    }

    let warning, phone_name, phone_id, digits, request, reveal, result: String
    let hello, answer, finish: String
    let to_computer, to_phone: Message
}

@Suite(.serialized) struct SwiftVectorsTests {
    private let file = RemoteVectors.folder.appendingPathComponent("pairing-swift.json")
    private let name = "\u{5d4}\u{5d0}\u{5d9}\u{5d9}\u{5e4}\u{5d5}\u{5df} \"1\" \u{1f4f1}"

    private func swiftOneTimeKey() throws -> P256.KeyAgreement.PrivateKey {
        try vectors.oneTimeKey("swift")
    }

    /// Set `WRITE_SWIFT_VECTORS=1` to make the file again. ECDSA in Swift is
    /// random, so the signatures and nothing else change.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["WRITE_SWIFT_VECTORS"] == "1"))
    func write() async throws {
        let pairing = try vectors.phonePairing(name: name, nonce: Data(repeating: 7, count: 32))
        let request = try await pairing.request(for: vectors.pairing.offer)
        let reveal = try TestComputer().reveal(for: request)
        let result = try TestComputer().result(for: request)
        let digits = try await pairing.digits(for: reveal)
        _ = try await pairing.finish(with: result, digitsConfirmed: true)

        let handshake = try vectors.phoneHandshake(oneTimeKey: swiftOneTimeKey())
        let answer = try await handshake.answer(to: vectors.session.hello)
        let publicKey = try swiftOneTimeKey().publicKey.x963Representation
        let values = vectors.sessionValues(phoneOneTimeKey: publicKey)
        let signature = try await vectors.signer("computer").signature(for: values.signatureBytes(role: .computer))
        let finish = encodeWire(
            "session.finish",
            [("session_id", .string(values.sessionID.base64URL)), ("signature", .string(signature.base64URL))])
        let phone = try await handshake.finish(with: finish)
        let computer = try vectors.computerSession(phoneOneTimeKey: publicKey)
        let toComputer = Data("{\"text\":\"\u{5e9}\u{5dc}\u{5d5}\u{5dd} from Swift\"}".utf8)
        let toPhone = Data("{\"text\":\"to the Swift phone\"}".utf8)

        let made = SwiftVectors(
            warning: "TEST KEYS ONLY. Everybody can make these private keys again.", phone_name: name,
            phone_id: vectors.pairing.phone_id, digits: digits, request: request, reveal: reveal, result: result,
            hello: vectors.session.hello, answer: answer, finish: finish,
            to_computer: .init(
                type: "chats.send", body: toComputer.hex,
                wire: try await phone.seal(type: "chats.send", body: toComputer)),
            to_phone: .init(
                type: "chats.event", body: toPhone.hex,
                wire: try await computer.seal(type: "chats.event", body: toPhone)))
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        try (encoder.encode(made) + Data("\n".utf8)).write(to: file, options: .atomic)
    }

    @Test func theCommittedFileStillWorks() async throws {
        let made = try JSONDecoder().decode(SwiftVectors.self, from: Data(contentsOf: file))
        let pairing = try vectors.phonePairing(name: name, nonce: Data(repeating: 7, count: 32))
        #expect(try await pairing.request(for: vectors.pairing.offer) == made.request)
        #expect(try await pairing.digits(for: made.reveal) == made.digits)
        #expect(try await pairing.finish(with: made.result, digitsConfirmed: true) == vectors.pairedComputer)

        let handshake = try vectors.phoneHandshake(oneTimeKey: swiftOneTimeKey())
        _ = try await handshake.answer(to: made.hello)
        let phone = try await handshake.finish(with: made.finish)
        #expect(try await phone.open(made.to_phone.wire).body.hex == made.to_phone.body)
        let computer = try vectors.computerSession(phoneOneTimeKey: swiftOneTimeKey().publicKey.x963Representation)
        #expect(try await computer.open(made.to_computer.wire).body.hex == made.to_computer.body)
    }
}
