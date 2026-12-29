import Foundation

/// Why the direct route does not work. The person sees it in the details of a computer.
public enum RouteProblem: Error, Equatable, Sendable {
    case noAnswer
    /// Another TLS key answered. The phone sent nothing.
    case wrongKey
    /// The phone does not allow this app to use the local network. A socket also throws this while
    /// the question of iOS is open. A `RouteStatus` has it only after the person refused.
    case localAccessRefused
    /// The computer had no list of removed phones for 24 hours. It must reach our server first.
    case serverNeeded
    case failure(RelayFailure)
}

/// One TLS WebSocket to a computer. The app has a real one; tests have a fake one.
public protocol DirectSocket: Sendable {
    /// Connects. It calls `accepts` with the SHA-256 hash of the public key of the computer
    /// before it sends any data after the TLS handshake. When the answer is false, it closes.
    /// It can throw `RouteProblem.localAccessRefused`.
    func open(accepts: @escaping @Sendable (Data) -> Bool) async throws
    func send(_ message: Data) async throws
    func receive() async throws -> Data
    /// Returns when the computer answers.
    func ping() async throws
    /// Ends each call that waits. A call after it throws.
    func close()
}

/// The first two messages on a direct connection. `contracts/remote-control/README.md` has the
/// bytes.
enum DirectChallenge {
    /// The bytes that the device key signs.
    static func signedBytes(challenge: Data, computerID: String, phoneID: String, keyHash: Data) -> Data {
        var bytes = CanonicalBytes("skynet-remote/direct/answer")
        bytes.add(challenge)
        bytes.add(computerID)
        bytes.add(phoneID)
        bytes.add(keyHash)
        return bytes.data
    }

    static func read(_ message: Data) throws -> Data {
        guard let text = String(data: message, encoding: .utf8) else { throw RelayFailure.badEvent }
        do {
            var fields = try WireFields(text, kind: "direct.challenge")
            let challenge = try fields.bytes("challenge", count: 32)
            try fields.end()
            return challenge
        } catch {
            throw RelayFailure.badEvent
        }
    }

    static func answer(phoneID: String, signature: Data) -> Data {
        Data(
            encodeWire(
                "direct.answer", [("phone_id", .string(phoneID)), ("signature", .string(signature.base64URL))]
            ).utf8)
    }
}

/// What a direct connection needs to know of a pairing.
public struct DirectIdentity: Sendable {
    let computerID: String
    let phoneID: String
    let deviceKey: any RemoteKeySigner

    /// The device key never asks the person.
    public init(computerID: String, phoneID: String, deviceKey: any RemoteKeySigner) {
        self.computerID = computerID
        self.phoneID = phoneID
        self.deviceKey = deviceKey
    }
}

/// One connection straight to a computer. The computer makes a new session for each connection,
/// so this value opens only one time.
public actor DirectRoute: RemoteRoute {
    /// The limit of the listener.
    static let maxMessageBytes = 256 * 1024
    static let pingTime = Duration.seconds(10)
    /// The phone closes a connection that gave no message and no pong for this time.
    static let silenceTime = Duration.seconds(30)
    /// A live computer on the same network answers a check in this time.
    static let probeTime = Duration.seconds(2)

    private let socket: any DirectSocket
    private let keyHash: Data
    private let identity: DirectIdentity
    private let clock: any Clock<Duration>
    private var isUsed = false
    private var isOpen = false
    private(set) var problem: RouteProblem?

    public init(
        socket: any DirectSocket, keyHash: Data, identity: DirectIdentity,
        clock: any Clock<Duration> = ContinuousClock()
    ) {
        self.socket = socket
        self.keyHash = keyHash
        self.identity = identity
        self.clock = clock
    }

    /// The direct connection has no ids of its own. The topics continue from their event ids.
    public func events(after lastEventID: String?) async throws -> AsyncThrowingStream<RelayFrame, any Error> {
        guard !isUsed else { throw RelayFailure.unreachable }
        isUsed = true
        do {
            try await withTaskCancellationHandler {
                try await identify()
            } onCancel: { [socket] in
                socket.close()
            }
            try Task.checkCancellation()
        } catch {
            socket.close()
            problem = problem ?? error as? RouteProblem
            throw RelayFailure(error)
        }
        isOpen = true
        return messages()
    }

    public func post(_ batch: [Data]) async throws {
        guard isOpen else { throw RelayFailure.unreachable }
        guard batch.allSatisfy({ $0.count <= Self.maxMessageBytes }) else { throw RelayFailure.limit }
        for message in batch { try await socket.send(message) }
    }

    /// Checks at once if the computer still answers. If not, the connection ends.
    func probe() async {
        guard isOpen else { return }
        let timeout = Task { [socket, clock] in
            guard (try? await clock.sleep(for: Self.probeTime)) != nil else { return }
            socket.close()
        }
        defer { timeout.cancel() }
        do { try await socket.ping() } catch { socket.close() }
    }

    /// Checks the key of the computer, then proves which phone this is.
    private func identify() async throws {
        let key = KeyCheck(expected: keyHash)
        do {
            try await socket.open { key.accepts($0) }
        } catch {
            if key.result == false { throw RouteProblem.wrongKey }
            throw error
        }
        // A socket that never asked, for example after a resumed TLS session, is not good.
        guard key.result == true else { throw RouteProblem.wrongKey }
        let challenge = try DirectChallenge.read(try await socket.receive())
        let signature = try await identity.deviceKey.signature(
            for: DirectChallenge.signedBytes(
                challenge: challenge, computerID: identity.computerID, phoneID: identity.phoneID, keyHash: keyHash))
        try await socket.send(DirectChallenge.answer(phoneID: identity.phoneID, signature: signature))
    }

    private func messages() -> AsyncThrowingStream<RelayFrame, any Error> {
        let (stream, continuation) = AsyncThrowingStream<RelayFrame, any Error>.makeStream()
        let life = LifeSign(clock.stopwatch())
        // This connection has one computer at the other end, and it answered.
        continuation.yield(.computerOnline(true))
        let reader = Task { [socket] in
            do {
                while true {
                    let body = try await socket.receive()
                    life.touch()
                    continuation.yield(.message(id: nil, body: body))
                }
            } catch {
                continuation.finish(throwing: error)
            }
        }
        let heart = Task { [socket, clock] in
            while (try? await clock.sleep(for: Self.pingTime)) != nil {
                guard life.silence < Self.silenceTime else { return socket.close() }
                Task {
                    do {
                        try await socket.ping()
                        life.touch()
                    } catch {
                        socket.close()
                    }
                }
            }
        }
        continuation.onTermination = { [socket] _ in
            reader.cancel()
            heart.cancel()
            socket.close()
        }
        return stream
    }
}

/// The time since the last message or pong.
private final class LifeSign: @unchecked Sendable {
    private let elapsed: @Sendable () -> Duration
    private let lock = NSLock()
    private var last = Duration.zero

    init(_ elapsed: @escaping @Sendable () -> Duration) { self.elapsed = elapsed }

    var silence: Duration { lock.withLock { elapsed() - last } }

    func touch() { lock.withLock { last = elapsed() } }
}

/// Compares the key of the computer. The socket calls it on its own queue.
private final class KeyCheck: @unchecked Sendable {
    private let expected: Data
    private let lock = NSLock()
    private var isAccepted: Bool?

    init(expected: Data) { self.expected = expected }

    /// Nothing before the socket asked.
    var result: Bool? { lock.withLock { isAccepted } }

    func accepts(_ hash: Data) -> Bool {
        lock.withLock {
            let isSame = expected.count == 32 && hash == expected && isAccepted != false
            isAccepted = isSame
            return isSame
        }
    }
}

/// The hash of a TLS key covers its SubjectPublicKeyInfo. Apple gives only the key itself.
enum DirectKey {
    private static let p256Header = Data([
        0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x02, 0x01,
        0x06, 0x08, 0x2A, 0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00,
    ])

    /// Takes an uncompressed P-256 key. Each other key gives nothing.
    static func publicKeyInfo(p256 key: Data) -> Data? {
        key.count == 65 && key.first == 0x04 ? p256Header + key : nil
    }
}
