import Foundation

@testable import SkynetCore

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The vectors that Python made. The keys in them are test keys.
struct RemoteVectors: Decodable, Sendable {
    struct Pairing: Decodable, Sendable {
        let account, phone_name, qr_text, typing_code, computer_nonce, phone_nonce: String
        let computer_id, phone_id, commitment: String
        let offer_bytes, request_bytes, transcript, transcript_hash, reveal_bytes, result_bytes, digits: String
        let offer, request, reveal, result: String
    }

    struct Message: Decodable, Sendable {
        let type, nonce, body, header_bytes, wire: String
        let counter: Int
    }

    struct Session: Decodable, Sendable {
        let session_id, transcript, transcript_hash, phone_signature_bytes, computer_signature_bytes: String
        let hello, answer, finish: String
        let to_computer, to_phone: Message
    }

    struct Invalid: Decodable, Sendable {
        let name, side, step, error, wire: String
    }

    struct StrictJSON: Decodable, Sendable {
        let name, wire: String
        let accepted: Bool
    }

    struct PhoneName: Decodable, Sendable {
        let typed, clean: String
    }

    struct TypedCode: Decodable, Sendable {
        let name, text: String
        let same_as: String?
    }

    struct QRText: Decodable, Sendable {
        let name, text: String
        let error: String?
    }

    struct Confirmation: Decodable, Sendable {
        let code: String
        let confirmed: Bool?
        let error: String?
    }

    let keys: [String: String]
    let pairing: Pairing
    let session: Session
    let invalid: [Invalid]
    let strict_json: [StrictJSON]
    let confirmations: [Confirmation]
    let phone_names: [PhoneName]
    let typed_codes: [TypedCode]
    let qr_texts: [QRText]

    static let folder = URL(fileURLWithPath: #filePath)
        .appendingPathComponent("../../../../../../../contracts/remote-control/vectors").standardizedFileURL

    static let shared: RemoteVectors = {
        do {
            let data = try Data(contentsOf: folder.appendingPathComponent("pairing.json"))
            return try JSONDecoder().decode(RemoteVectors.self, from: data)
        } catch {
            fatalError("Cannot read the vectors: \(error)")
        }
    }()

    /// Makes TEST bytes from their public name, in the same way as the generator.
    static func testBytes(_ name: String, count: Int) -> Data {
        Data(Data(SHA256.hash(data: Data("skynet-remote TEST ONLY \(name)".utf8))).prefix(count))
    }

    static func privateKey(_ name: String) -> Data { [0] + testBytes(name, count: 31) }

    func publicKey(_ name: String) -> Data { Data(hex: keys[name]!) }
    func signer(_ name: String) throws -> SoftwareKeySigner {
        try SoftwareKeySigner(rawRepresentation: Self.privateKey("\(name) key"))
    }
    func oneTimeKey(_ name: String) throws -> P256.KeyAgreement.PrivateKey {
        try P256.KeyAgreement.PrivateKey(rawRepresentation: Self.privateKey("\(name) one-time key"))
    }

    /// The secret as the parser of the product reads it.
    var pairingSecret: Data {
        get throws { try PairingCode(scanned: pairing.qr_text).secret }
    }

    var pairedComputer: PairedComputer {
        PairedComputer(
            computerID: pairing.computer_id, computerKey: publicKey("computer"), account: pairing.account)
    }

    /// A phone with the fixed values of the vectors.
    func phonePairing(
        code: PairingCode? = nil, account: String? = nil, name: String? = nil, nonce: Data? = nil,
        deviceKey: Data? = nil, commandKey: Data? = nil, clock: RemoteClock = .system
    ) throws -> PhonePairing {
        try PhonePairing(
            code: code ?? PairingCode(scanned: pairing.qr_text), account: account ?? pairing.account,
            phoneName: name ?? pairing.phone_name, deviceKey: deviceKey ?? publicKey("device"),
            commandKey: commandKey ?? publicKey("command"), phoneNonce: nonce ?? Data(hex: pairing.phone_nonce),
            clock: clock)
    }

    func phoneHandshake(
        oneTimeKey: P256.KeyAgreement.PrivateKey? = nil, clock: RemoteClock = .system
    ) throws -> PhoneHandshake {
        try PhoneHandshake(
            computer: pairedComputer, deviceKey: signer("device"), commandKey: publicKey("command"),
            oneTimeKey: oneTimeKey ?? self.oneTimeKey("phone"), clock: clock)
    }

    func sessionValues(phoneOneTimeKey: Data? = nil) -> SessionValues {
        SessionValues(
            computerVersions: [1], phoneVersions: [1], version: 1, computerID: pairing.computer_id,
            phoneID: pairing.phone_id, computerKey: publicKey("computer"), deviceKey: publicKey("device"),
            commandKey: publicKey("command"), sessionID: Data(hex: session.session_id),
            computerOneTimeKey: publicKey("computer_one_time"),
            phoneOneTimeKey: phoneOneTimeKey ?? publicKey("phone_one_time"))
    }

    /// The fixed session as the computer has it.
    func computerSession(phoneOneTimeKey: Data? = nil) throws -> RemoteSession {
        try RemoteSession(
            values: sessionValues(phoneOneTimeKey: phoneOneTimeKey), role: .computer,
            oneTimeKey: oneTimeKey("computer"),
            deadline: Deadline(seconds: RemoteSession.maxSeconds, clock: .system))
    }
}

/// The computer side of the last two pairing messages, with the fixed nonce.
struct TestComputer {
    let vectors = RemoteVectors.shared

    func transcript(for request: String) throws -> Data {
        var fields = try WireFields(request, kind: "pair.request")
        let commitment = Data(hex: vectors.pairing.commitment)
        let values = PairingValues(
            computerVersions: [1], phoneVersions: try fields.versions(), version: 1,
            account: try fields.string("account"), computerID: try fields.deviceID("computer_id"),
            computerKey: vectors.publicKey("computer"), commitment: commitment,
            phoneName: try fields.string("phone_name"), deviceKey: try fields.publicKey("device_key"),
            commandKey: try fields.publicKey("command_key"), phoneNonce: try fields.bytes("phone_nonce", count: 32))
        try PairingCrypto.check(
            fields.bytes("mac", count: 32), secret: vectors.pairingSecret, role: .phone, data: values.requestBytes)
        return values.transcript(computerNonce: Data(hex: vectors.pairing.computer_nonce))
    }

    func reveal(for request: String) throws -> String {
        let data = PairingCrypto.revealBytes(transcript: try transcript(for: request))
        return encodeWire(
            "pair.reveal",
            [
                ("computer_nonce", .string(Data(hex: vectors.pairing.computer_nonce).base64URL)),
                ("mac", .string(try PairingCrypto.mac(secret: vectors.pairingSecret, role: .computer, data: data).base64URL)),
            ])
    }

    func result(for request: String, decision: String = "allowed") throws -> String {
        let data = PairingCrypto.resultBytes(transcript: try transcript(for: request), decision: decision)
        return encodeWire(
            "pair.result",
            [
                ("decision", .string(decision)),
                ("mac", .string(try PairingCrypto.mac(secret: vectors.pairingSecret, role: .computer, data: data).base64URL)),
            ])
    }
}

/// Clocks that a test moves.
final class TestClock: @unchecked Sendable {
    var steady: TimeInterval = 1000
    var wall: TimeInterval = 5000

    var clock: RemoteClock { RemoteClock(steady: { self.steady }, wall: { self.wall }) }
}

extension Data {
    init(hex: String) {
        let digits = Array(hex.utf8)
        self.init(
            stride(from: 0, to: digits.count, by: 2).map {
                UInt8(String(decoding: digits[$0..<$0 + 2], as: UTF8.self), radix: 16)!
            })
    }

    var hex: String { map { String(format: "%02x", $0) }.joined() }
}
