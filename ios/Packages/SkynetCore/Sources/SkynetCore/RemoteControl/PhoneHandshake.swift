import Foundation

#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The phone side of the three messages that open one session.
///
/// Each step works once. An error ends the handshake. The phone gets no
/// `RemoteSession`, so it can send no content, before the signature of the
/// paired computer is correct.
public actor PhoneHandshake {
    private enum Step {
        case start
        case answered(SessionValues, session: Deadline)
        case ended
    }

    static let handshakeSeconds: TimeInterval = 60

    private let computer: PairedComputer
    private let deviceKey: any RemoteKeySigner
    private let commandKey: Data
    private var oneTimeKey: P256.KeyAgreement.PrivateKey?
    private let clock: RemoteClock
    private let deadline: Deadline
    private var step = Step.start

    /// - Parameters:
    ///   - computer: The stored computer.
    ///   - deviceKey: The key that signs sessions and asks the person nothing.
    ///   - commandKey: The public key that needs Face ID or the passcode.
    public init(computer: PairedComputer, deviceKey: any RemoteKeySigner, commandKey: Data) throws {
        try self.init(
            computer: computer, deviceKey: deviceKey, commandKey: commandKey, oneTimeKey: .init(), clock: .system)
    }

    /// Only tests choose the one-time key and the clock.
    init(
        computer: PairedComputer, deviceKey: any RemoteKeySigner, commandKey: Data,
        oneTimeKey: P256.KeyAgreement.PrivateKey, clock: RemoteClock
    ) throws {
        try checkPublicKey(computer.computerKey)
        try checkPublicKey(deviceKey.publicKey)
        try checkPublicKey(commandKey)
        guard computer.computerID == remoteComputerID(for: computer.computerKey) else {
            throw RemoteControlError.wrongComputer
        }
        self.computer = computer
        self.deviceKey = deviceKey
        self.commandKey = commandKey
        self.oneTimeKey = oneTimeKey
        self.clock = clock
        deadline = Deadline(seconds: Self.handshakeSeconds, clock: clock)
    }

    /// Checks message 1 and signs message 2.
    public func answer(to hello: String) async throws -> String {
        guard case .start = step else { throw end(.wrongState) }
        // Before the first suspension, so a second call at the same time is refused.
        step = .ended
        do {
            let (values, session) = try read(hello)
            let signature = try await deviceKey.signature(for: values.signatureBytes(role: .phone))
            guard oneTimeKey != nil else { throw RemoteControlError.wrongState }
            step = .answered(values, session: session)
            return encodeWire(
                "session.answer",
                [
                    ("versions", .array(values.phoneVersions.map(WireValue.integer))),
                    ("session_id", .string(values.sessionID.base64URL)),
                    ("one_time_key", .string(values.phoneOneTimeKey.base64URL)),
                    ("signature", .string(signature.base64URL)),
                ])
        } catch {
            oneTimeKey = nil
            throw error
        }
    }

    /// Checks the signature of the computer in message 3 and opens the session.
    public func finish(with finish: String) throws -> RemoteSession {
        guard case .answered(let values, let session) = step, let oneTimeKey else { throw end(.wrongState) }
        _ = end(.wrongState)
        guard !deadline.passed else { throw RemoteControlError.expired }
        var fields = try WireFields(finish, kind: "session.finish")
        let sessionID = try fields.bytes("session_id", count: 32)
        let signature = try fields.bytes("signature", count: signatureByteCount)
        try fields.end()
        guard sessionID == values.sessionID else { throw RemoteControlError.wrongSession }
        try verifyRemoteSignature(
            signature, of: values.signatureBytes(role: .computer), publicKey: computer.computerKey)
        return try RemoteSession(values: values, role: .phone, oneTimeKey: oneTimeKey, deadline: session)
    }

    private func read(_ hello: String) throws -> (SessionValues, Deadline) {
        guard !deadline.passed else { throw RemoteControlError.expired }
        guard let oneTimeKey else { throw RemoteControlError.wrongState }
        let session = Deadline(seconds: RemoteSession.maxSeconds, clock: clock)
        var fields = try WireFields(hello, kind: "session.hello")
        let versions = try fields.versions()
        let computerID = try fields.deviceID("computer_id")
        let phoneID = try fields.deviceID("phone_id")
        let sessionID = try fields.bytes("session_id", count: 32)
        let computerOneTimeKey = try fields.publicKey("one_time_key")
        try fields.end()
        guard computerID == computer.computerID else { throw RemoteControlError.wrongComputer }
        guard phoneID == remotePhoneID(deviceKey: deviceKey.publicKey, commandKey: commandKey) else {
            throw RemoteControlError.wrongPhone
        }
        let values = SessionValues(
            computerVersions: versions, phoneVersions: remoteControlVersions,
            version: try chooseVersion(computer: versions, phone: remoteControlVersions),
            computerID: computerID, phoneID: phoneID, computerKey: computer.computerKey,
            deviceKey: deviceKey.publicKey, commandKey: commandKey, sessionID: sessionID,
            computerOneTimeKey: computerOneTimeKey, phoneOneTimeKey: oneTimeKey.publicKey.x963Representation)
        try values.checkKeysDiffer()
        return (values, session)
    }

    /// Ends the handshake and drops the one-time key.
    private func end(_ error: RemoteControlError) -> RemoteControlError {
        step = .ended
        oneTimeKey = nil
        return error
    }
}
