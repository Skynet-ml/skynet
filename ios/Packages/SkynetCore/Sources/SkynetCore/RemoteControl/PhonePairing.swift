import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// A computer that a person paired with this phone. The caller stores it.
public struct PairedComputer: Sendable, Equatable {
    public let computerID: String
    public let computerKey: Data
    public let account: String

    public init(computerID: String, computerKey: Data, account: String) {
        self.computerID = computerID
        self.computerKey = computerKey
        self.account = account
    }
}

/// All values that both sides must agree on before the computer shows its nonce.
struct PairingValues: Sendable {
    var computerVersions: [Int]
    var phoneVersions: [Int]
    var version: Int
    var account: String
    var computerID: String
    var computerKey: Data
    var commitment: Data
    var phoneName: String
    var deviceKey: Data
    var commandKey: Data
    var phoneNonce: Data

    var requestBytes: Data {
        fields("skynet-remote/pair/request").data
    }

    func transcript(computerNonce: Data) -> Data {
        var bytes = fields("skynet-remote/pair/transcript")
        bytes.add(computerNonce)
        return bytes.data
    }

    private func fields(_ label: StaticString) -> CanonicalBytes {
        var bytes = CanonicalBytes(label)
        bytes.add(RemoteRole.computer)
        bytes.add(RemoteRole.phone)
        bytes.add(computerVersions)
        bytes.add(phoneVersions)
        bytes.add(version)
        bytes.add(account)
        bytes.add(computerID)
        bytes.add(computerKey)
        bytes.add(commitment)
        bytes.add(phoneName)
        bytes.add(deviceKey)
        bytes.add(commandKey)
        bytes.add(phoneNonce)
        return bytes
    }
}

/// The byte forms and keys that come from the pairing secret.
enum PairingCrypto {
    static func offerBytes(
        versions: [Int], account: String, computerID: String, computerKey: Data, commitment: Data
    ) -> Data {
        var bytes = CanonicalBytes("skynet-remote/pair/offer")
        bytes.add(RemoteRole.computer)
        bytes.add(RemoteRole.phone)
        bytes.add(versions)
        bytes.add(account)
        bytes.add(computerID)
        bytes.add(computerKey)
        bytes.add(commitment)
        return bytes.data
    }

    static func commitment(nonce: Data, computerKey: Data) -> Data {
        var bytes = CanonicalBytes("skynet-remote/pair/commitment")
        bytes.add(nonce)
        bytes.add(computerKey)
        return Data(SHA256.hash(data: bytes.data))
    }

    static func revealBytes(transcript: Data) -> Data {
        var bytes = CanonicalBytes("skynet-remote/pair/reveal")
        bytes.add(transcript)
        return bytes.data
    }

    static func resultBytes(transcript: Data, decision: String) -> Data {
        var bytes = CanonicalBytes("skynet-remote/pair/result")
        bytes.add(transcript)
        bytes.add(decision)
        return bytes.data
    }

    /// One MAC key for each role, so nobody can send a message back to its sender.
    static func macKey(secret: Data, role: RemoteRole) -> SymmetricKey {
        var info = CanonicalBytes("skynet-remote/pair/mac-key")
        info.add(role)
        return HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: secret), info: info.data, outputByteCount: 32)
    }

    static func mac(secret: Data, role: RemoteRole, data: Data) -> Data {
        Data(HMAC<SHA256>.authenticationCode(for: data, using: macKey(secret: secret, role: role)))
    }

    /// Compares in constant time.
    static func check(_ mac: Data, secret: Data, role: RemoteRole, data: Data) throws {
        guard
            HMAC<SHA256>.isValidAuthenticationCode(
                mac, authenticating: data, using: macKey(secret: secret, role: role))
        else { throw RemoteControlError.badMAC }
    }

    static func digits(secret: Data, transcript: Data) -> String {
        var info = CanonicalBytes("skynet-remote/pair/digits")
        info.add(RemoteRole.computer)
        info.add(RemoteRole.phone)
        let key = HKDF<SHA256>.deriveKey(
            inputKeyMaterial: SymmetricKey(data: secret), salt: Data(SHA256.hash(data: transcript)),
            info: info.data, outputByteCount: 8)
        let number = key.withUnsafeBytes { $0.reduce(UInt64(0)) { $0 << 8 | UInt64($1) } }
        let digits = String(number % 1_000_000)
        return String(repeating: "0", count: 6 - digits.count) + digits
    }
}

/// The phone side of one pairing: offer, request, reveal, result.
///
/// Each step works once and in order. Each error ends the pairing, so a server
/// gets one chance in a million to show the same digits for one code entry.
public actor PhonePairing {
    private enum Step {
        case start
        case requested(PairingValues)
        case compared(PairingValues, transcript: Data)
        case ended
    }

    static let stepSeconds: TimeInterval = 5 * 60

    private let code: PairingCode
    private let account: String
    private let phoneName: String
    private let deviceKey: Data
    private let commandKey: Data
    private let phoneNonce: Data
    private let clock: RemoteClock
    private var deadline: Deadline
    private var step = Step.start

    /// - Parameters:
    ///   - account: The account that is signed in on this phone, not one from a message.
    ///   - deviceKey: Public key that signs sessions.
    ///   - commandKey: Public key that needs Face ID or the passcode.
    public init(code: PairingCode, account: String, phoneName: String, deviceKey: Data, commandKey: Data) throws {
        try self.init(
            code: code, account: account, phoneName: phoneName, deviceKey: deviceKey, commandKey: commandKey,
            phoneNonce: SymmetricKey(size: .bits256).withUnsafeBytes { Data($0) }, clock: .system)
    }

    /// Only tests choose the nonce and the clock.
    init(
        code: PairingCode, account: String, phoneName: String, deviceKey: Data, commandKey: Data,
        phoneNonce: Data, clock: RemoteClock
    ) throws {
        let name = cleanPhoneName(phoneName)
        guard !name.isEmpty, (1...256).contains(account.utf8.count) else { throw RemoteControlError.malformed }
        try checkPublicKey(deviceKey)
        try checkPublicKey(commandKey)
        self.code = code
        self.account = account
        self.phoneName = name
        self.deviceKey = deviceKey
        self.commandKey = commandKey
        self.phoneNonce = phoneNonce
        self.clock = clock
        deadline = Deadline(seconds: Self.stepSeconds, clock: clock)
    }

    /// Checks message 1 and makes message 2.
    public func request(for offer: String) throws -> String {
        guard case .start = try takeStep() else { throw RemoteControlError.wrongState }
        var fields = try WireFields(offer, kind: "pair.offer")
        let versions = try fields.versions()
        let offeredAccount = try fields.string("account")
        guard (1...256).contains(offeredAccount.utf8.count) else { throw RemoteControlError.malformed }
        let computerID = try fields.deviceID("computer_id")
        let computerKey = try fields.publicKey("computer_key")
        let commitment = try fields.bytes("commitment", count: 32)
        let mac = try fields.bytes("mac", count: 32)
        try fields.end()

        try PairingCrypto.check(
            mac, secret: code.secret, role: .computer,
            data: PairingCrypto.offerBytes(
                versions: versions, account: offeredAccount, computerID: computerID, computerKey: computerKey,
                commitment: commitment))
        guard computerID == remoteComputerID(for: computerKey), computerID == code.computerID ?? computerID else {
            throw RemoteControlError.wrongComputer
        }
        guard sameBytes(offeredAccount, account) else { throw RemoteControlError.wrongAccount }
        guard Set([computerKey, deviceKey, commandKey]).count == 3 else { throw RemoteControlError.reusedKey }

        let values = PairingValues(
            computerVersions: versions, phoneVersions: remoteControlVersions,
            version: try chooseVersion(computer: versions, phone: remoteControlVersions), account: account,
            computerID: computerID, computerKey: computerKey, commitment: commitment, phoneName: phoneName,
            deviceKey: deviceKey, commandKey: commandKey, phoneNonce: phoneNonce)
        moveOn(to: .requested(values))
        return encodeWire(
            "pair.request",
            [
                ("versions", .array(remoteControlVersions.map(WireValue.integer))),
                ("account", .string(account)),
                ("computer_id", .string(computerID)),
                ("commitment", .string(commitment.base64URL)),
                ("phone_name", .string(phoneName)),
                ("device_key", .string(deviceKey.base64URL)),
                ("command_key", .string(commandKey.base64URL)),
                ("phone_nonce", .string(phoneNonce.base64URL)),
                (
                    "mac",
                    .string(
                        PairingCrypto.mac(secret: code.secret, role: .phone, data: values.requestBytes).base64URL)
                ),
            ])
    }

    /// Checks message 3 and returns the 6 digits to show.
    public func digits(for reveal: String) throws -> String {
        guard case .requested(let values) = try takeStep() else { throw RemoteControlError.wrongState }
        var fields = try WireFields(reveal, kind: "pair.reveal")
        let nonce = try fields.bytes("computer_nonce", count: 32)
        let mac = try fields.bytes("mac", count: 32)
        try fields.end()

        let transcript = values.transcript(computerNonce: nonce)
        try PairingCrypto.check(
            mac, secret: code.secret, role: .computer, data: PairingCrypto.revealBytes(transcript: transcript))
        guard PairingCrypto.commitment(nonce: nonce, computerKey: values.computerKey) == values.commitment else {
            throw RemoteControlError.badCommitment
        }
        moveOn(to: .compared(values, transcript: transcript))
        return PairingCrypto.digits(secret: code.secret, transcript: transcript)
    }

    /// Checks message 4. Only now the caller gets a computer to store.
    ///
    /// - Parameter digitsConfirmed: What the person said on this phone about
    ///   the digits on both screens. A typed code does not name the computer, so
    ///   it needs `true`. A QR code does, so `nil` (not asked) is enough there.
    public func finish(with result: String, digitsConfirmed: Bool?) throws -> PairedComputer {
        guard case .compared(let values, let transcript) = try takeStep() else { throw RemoteControlError.wrongState }
        var fields = try WireFields(result, kind: "pair.result")
        let decision = try fields.string("decision")
        let mac = try fields.bytes("mac", count: 32)
        try fields.end()
        guard decision == "allowed" || decision == "refused" else { throw RemoteControlError.malformed }

        try PairingCrypto.check(
            mac, secret: code.secret, role: .computer,
            data: PairingCrypto.resultBytes(transcript: transcript, decision: decision))
        guard decision == "allowed" else { throw RemoteControlError.refused }
        guard digitsConfirmed ?? (code.computerID != nil) else { throw RemoteControlError.digitsNotConfirmed }
        return PairedComputer(computerID: values.computerID, computerKey: values.computerKey, account: account)
    }

    /// Ends the pairing first, so an error in the step leaves it ended.
    private func takeStep() throws -> Step {
        let current = step
        step = .ended
        if case .ended = current { throw RemoteControlError.wrongState }
        guard !deadline.passed else { throw RemoteControlError.expired }
        return current
    }

    private func moveOn(to next: Step) {
        step = next
        deadline = Deadline(seconds: Self.stepSeconds, clock: clock)
    }
}
