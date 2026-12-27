import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// All values that both signatures and the traffic keys cover.
struct SessionValues: Sendable {
    var computerVersions: [Int]
    var phoneVersions: [Int]
    var version: Int
    var computerID: String
    var phoneID: String
    var computerKey: Data
    var deviceKey: Data
    var commandKey: Data
    var sessionID: Data
    var computerOneTimeKey: Data
    var phoneOneTimeKey: Data

    var transcript: Data {
        var bytes = CanonicalBytes("skynet-remote/session/transcript")
        bytes.add(RemoteRole.computer)
        bytes.add(RemoteRole.phone)
        bytes.add(computerVersions)
        bytes.add(phoneVersions)
        bytes.add(version)
        bytes.add(computerID)
        bytes.add(phoneID)
        bytes.add(computerKey)
        bytes.add(deviceKey)
        bytes.add(commandKey)
        bytes.add(sessionID)
        bytes.add(computerOneTimeKey)
        bytes.add(phoneOneTimeKey)
        return bytes.data
    }

    /// A signature of one role never fits the other.
    func signatureBytes(role: RemoteRole) -> Data {
        var bytes = CanonicalBytes("skynet-remote/session/signature")
        bytes.add(role)
        bytes.add(transcript)
        return bytes.data
    }

    func checkKeysDiffer() throws {
        guard Set([computerKey, deviceKey, commandKey, computerOneTimeKey, phoneOneTimeKey]).count == 5 else {
            throw RemoteControlError.reusedKey
        }
    }
}

/// A message that the other device made. `missed` counts the lost ones before it.
public struct RemoteMessage: Sendable, Equatable {
    public let type: String
    public let body: Data
    public let counter: Int
    public let missed: Int
}

/// One open session. It ends after 24 hours at most, or on `close`.
///
/// An actor has no copies, so no two messages can get the same nonce.
public actor RemoteSession {
    static let maxSeconds: TimeInterval = 24 * 60 * 60
    public static let maxBodyBytes = 190 * 1024
    // The base64 of the largest body, and at least 2 KB for the header.
    static let maxWireBytes = 256 * 1024
    private static let tagBytes = 16

    public nonisolated let sessionID: Data
    public nonisolated let version: Int
    private let values: SessionValues
    private let role: RemoteRole
    private var keys: (send: SymmetricKey, receive: SymmetricKey)?
    private let deadline: Deadline
    private var sent = 0
    private var received = 0
    private var endReason = RemoteControlError.closed

    /// Only a finished handshake calls this. The deadline counts from the start of the handshake.
    init(
        values: SessionValues, role: RemoteRole, oneTimeKey: P256.KeyAgreement.PrivateKey, deadline: Deadline
    ) throws {
        let peerKey = role == .phone ? values.computerOneTimeKey : values.phoneOneTimeKey
        guard let peer = try? P256.KeyAgreement.PublicKey(x963Representation: peerKey) else {
            throw RemoteControlError.badKey
        }
        let secret = try oneTimeKey.sharedSecretFromKeyAgreement(with: peer)
        let salt = Data(SHA256.hash(data: values.transcript))
        func trafficKey(_ sender: RemoteRole) -> SymmetricKey {
            var info = CanonicalBytes("skynet-remote/session/traffic-key")
            info.add(sender)
            return secret.hkdfDerivedSymmetricKey(
                using: SHA256.self, salt: salt, sharedInfo: info.data, outputByteCount: 32)
        }
        keys = (send: trafficKey(role), receive: trafficKey(role.other))
        sessionID = values.sessionID
        version = values.version
        self.values = values
        self.role = role
        self.deadline = deadline
    }

    /// Drops the keys. Every later use is refused.
    public func close() {
        keys = nil
    }

    /// Tells if the time of the session is over, and drops its keys then.
    ///
    /// The module has no timer. The owner of the connection must call this
    /// regularly, or an idle session keeps its keys after 24 hours.
    public func isExpired() -> Bool {
        if keys != nil, deadline.passed {
            keys = nil
            endReason = .expired
        }
        return endReason == .expired
    }

    /// Encrypts one message for the other device.
    public func seal(type: String, body: Data) throws -> String {
        let key = try openKeys().send
        guard isMessageType(type) else { throw RemoteControlError.malformed }
        guard body.count <= Self.maxBodyBytes else { throw RemoteControlError.tooLarge }
        guard sent < maxJSONInteger else { throw RemoteControlError.sessionFull }
        // Counts before the encryption, so an error can never free a used nonce.
        sent += 1
        let header = headerBytes(sender: role, counter: sent, type: type, size: body.count)
        let box = try ChaChaPoly.seal(body, using: key, nonce: nonce(sent), authenticating: header)
        return encodeWire(
            "session.message",
            [
                (
                    "header",
                    .object([
                        "versions": .array(versions(of: role).map(WireValue.integer)),
                        "computer_id": .string(values.computerID),
                        "phone_id": .string(values.phoneID),
                        "session_id": .string(values.sessionID.base64URL),
                        "counter": .integer(sent),
                        "type": .string(type),
                        "size": .integer(body.count),
                    ])
                ),
                ("ciphertext", .string((box.ciphertext + box.tag).base64URL)),
            ])
    }

    /// Checks and decrypts one message. A refused message changes nothing.
    public func open(_ text: String) throws -> RemoteMessage {
        let key = try openKeys().receive
        var fields = try WireFields(text, kind: "session.message", limit: Self.maxWireBytes)
        var header = try WireFields(fields.value("header"))
        let box = try fields.bytes("ciphertext")
        try fields.end()
        let versions = try header.versions()
        let computerID = try header.deviceID("computer_id")
        let phoneID = try header.deviceID("phone_id")
        let sessionID = try header.bytes("session_id", count: 32)
        let counter = try header.integer("counter")
        let type = try header.string("type")
        let size = try header.integer("size")
        try header.end()
        guard isMessageType(type) else { throw RemoteControlError.malformed }

        guard sessionID == values.sessionID else { throw RemoteControlError.wrongSession }
        guard computerID == values.computerID else { throw RemoteControlError.wrongComputer }
        guard phoneID == values.phoneID else { throw RemoteControlError.wrongPhone }
        guard versions == self.versions(of: role.other) else { throw RemoteControlError.badMessage }
        guard size <= Self.maxBodyBytes else { throw RemoteControlError.tooLarge }
        guard box.count == size + Self.tagBytes, counter >= 1 else { throw RemoteControlError.malformed }
        guard counter > received else { throw RemoteControlError.replayed }

        let data = headerBytes(sender: role.other, counter: counter, type: type, size: size)
        guard
            let sealed = try? ChaChaPoly.SealedBox(
                nonce: nonce(counter), ciphertext: box.prefix(size), tag: box.suffix(Self.tagBytes)),
            let body = try? ChaChaPoly.open(sealed, using: key, authenticating: data)
        else { throw RemoteControlError.badMessage }
        let missed = counter - received - 1
        received = counter
        return RemoteMessage(type: type, body: body, counter: counter, missed: missed)
    }

    private func openKeys() throws -> (send: SymmetricKey, receive: SymmetricKey) {
        guard !isExpired(), let keys else { throw endReason }
        return keys
    }

    private func versions(of sender: RemoteRole) -> [Int] {
        sender == .computer ? values.computerVersions : values.phoneVersions
    }

    /// The bytes that the cipher authenticates but does not hide.
    func headerBytes(sender: RemoteRole, counter: Int, type: String, size: Int) -> Data {
        var bytes = CanonicalBytes("skynet-remote/session/message")
        bytes.add(sender)
        bytes.add(values.version)
        bytes.add(versions(of: sender))
        bytes.add(values.computerID)
        bytes.add(values.phoneID)
        bytes.add(values.sessionID)
        bytes.add(counter)
        bytes.add(type)
        bytes.add(size)
        return bytes.data
    }

    /// 4 zero bytes and the counter in 8 bytes. Each key encrypts in one direction of one session only.
    private func nonce(_ counter: Int) throws -> ChaChaPoly.Nonce {
        try ChaChaPoly.Nonce(data: Data(count: 4) + withUnsafeBytes(of: UInt64(counter).bigEndian) { Data($0) })
    }
}

/// This module does not know the list of names, only their form.
private func isMessageType(_ type: String) -> Bool {
    (1...64).contains(type.utf8.count)
        && type.utf8.allSatisfy {
            (UInt8(ascii: "a")...UInt8(ascii: "z")).contains($0) || $0 == UInt8(ascii: "_") || $0 == UInt8(ascii: ".")
        }
}
